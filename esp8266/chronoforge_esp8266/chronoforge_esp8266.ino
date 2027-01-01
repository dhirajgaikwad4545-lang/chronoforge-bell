/*
  CHRONOFORGE - ESP8266 NODEMCU
  Automatic Institutional Bell System
  (College Wi-Fi + Sophos/Cyberoam Captive Portal + Render Cloud Sync + Direct LAN)

  Features:
  - College Wi-Fi connection with auto-reconnect
  - Sophos / Cyberoam captive portal login (/login.xml, mode=191)
    with fallback to /httpclient.html form POST
  - Sophos session keepalive (/live, mode=192) so it stays logged in
  - Connectivity check (http://connectivitycheck.gstatic.com/generate_204)
  - Auto-retries NTP (IST UTC+5:30) right after Sophos login succeeds
  - Render Cloud Polling over HTTPS (X-Device-Key auth)
  - Local HTTP API: /, /status, /time, /schedule (GET/POST),
    /bell/test (GET/POST), /schedule/clear (GET/POST), /portal/login
  - Zero-dependency JSON parser (safe static buffer — no stack overflow!)
  - EEPROM persistence (up to 50 schedule rows)
  - Automatic bell at scheduled END time only
  - Manual bell test: exact 5 seconds (non-blocking)
  - Relay OFF immediately when Wi-Fi disconnects

  SECURITY NOTE:
  NEVER commit real Wi-Fi passwords, Sophos passwords, or DEVICE_API_KEY
  to GitHub. Fill in the placeholders locally in Arduino IDE only.
*/

#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <ESP8266HTTPClient.h>
#include <WiFiClient.h>
#include <WiFiClientSecure.h>
#include <EEPROM.h>
#include <time.h>
#include <sys/time.h>

// ============================================================================
// CONFIGURATION — Edit these locally in Arduino IDE before flashing
// ============================================================================

// 1) College Wi-Fi
const char* WIFI_SSID     = "YOUR_COLLEGE_WIFI_SSID";
const char* WIFI_PASSWORD = "YOUR_COLLEGE_WIFI_PASSWORD";

// 2) Sophos / Cyberoam Captive Portal
const bool     ENABLE_SOPHOS_LOGIN = true;
const char*    PORTAL_HOST         = "172.20.100.254";
const uint16_t PORTAL_PORT         = 8090;
const char*    SOPHOS_USERNAME     = "YOUR_SOPHOS_USERNAME";
const char*    SOPHOS_PASSWORD     = "YOUR_SOPHOS_PASSWORD";

// 3) Render Cloud Website Sync
const bool  ENABLE_CLOUD_SYNC = true;
const char* SERVER_BASE_URL   = "https://YOUR-APP.onrender.com"; // NO trailing slash
const char* DEVICE_API_KEY    = "YOUR_DEVICE_API_KEY";           // From Settings page

// Timers
const unsigned long SYNC_INTERVAL_MS          = 3000UL;   // Poll Render every 3s (fast & heap-safe over TLS)
const unsigned long HEARTBEAT_INTERVAL_MS     = 30000UL;  // Heartbeat every 30s
const unsigned long SOPHOS_KEEPALIVE_MS       = 150000UL; // Sophos /live every 2.5 min
const unsigned long PORTAL_RETRY_INTERVAL_MS  = 60000UL;  // Retry login if offline every 60s
const unsigned long WIFI_RETRY_MS             = 15000UL;

// Relay & EEPROM
#define RELAY_PIN         D1
#define BELL_RING_MS      10000UL // Automatic scheduled bell duration: 10 seconds
#define TEST_BELL_RING_MS 5000UL  // Manual Test Bell duration: 5 seconds
#define EEPROM_SIZE       4096
#define MAX_SCHEDULES     50

const char* FIRMWARE_VERSION = "ChronoForge ESP8266 v2.3 ChunkSync";

// ============================================================================
// DATA STRUCTURES
// ============================================================================

ESP8266WebServer server(80);

struct Schedule {
  char day[12];
  char period[4];
  char start[6];
  char end[6];
  char label[24];
  char tone[16];
};

struct StoredData {
  uint32_t magic;
  uint16_t count;
  uint16_t scheduleVersion;
  Schedule items[MAX_SCHEDULES];
};

StoredData data;
const uint32_t MAGIC = 0xCF2026A2UL;

bool bellActive = false;
unsigned long bellStartedAt = 0;
unsigned long activeBellDurationMs = BELL_RING_MS;
String lastExecutedCmdKey = "";
long pendingBellAckCmdId = -1;
unsigned long pendingBellAckDurationMs = 0;
String lastTriggeredKey = "";
String lastCloudSyncAt = "";

bool sophosLoggedIn = false;
bool internetReady = false;
bool ntpConfigured = false;
String lastPortalStatus = "Not checked";

unsigned long lastWiFiAttempt = 0;
unsigned long lastScheduleCheck = 0;
unsigned long lastSyncAt = 0;
unsigned long lastHeartbeatAt = 0;
unsigned long lastKeepaliveAt = 0;
unsigned long lastPortalAttempt = 0;

const char* dayNames[] = {
  "SUNDAY", "MONDAY", "TUESDAY", "WEDNESDAY",
  "THURSDAY", "FRIDAY", "SATURDAY"
};

// ============================================================================
// RELAY & TIME HELPERS
// ============================================================================

void relayOff() {
  digitalWrite(RELAY_PIN, HIGH); // Active-LOW relay -> HIGH is OFF
  bellActive = false;
}

void ringBell(unsigned long durationMs = BELL_RING_MS) {
  if (WiFi.status() != WL_CONNECTED) {
    relayOff();
    return;
  }
  digitalWrite(RELAY_PIN, LOW); // Relay ON
  bellActive = true;
  bellStartedAt = millis();
  activeBellDurationMs = durationMs;
  Serial.printf("[BELL] Relay ON (%lu seconds)\n", durationMs / 1000UL);
}

void startNTP() {
  configTime(19800, 0,
             "pool.ntp.org",
             "time.nist.gov",
             "time.google.com");
  ntpConfigured = true;
  Serial.println("[NTP] Sync requested (IST UTC+5:30)");
}

bool getValidTime(struct tm &t) {
  time_t now = time(nullptr);
  if (now < 1700000000) return false;
  return localtime_r(&now, &t);
}

String getFormattedTime() {
  struct tm t;
  if (!getValidTime(t)) return "";
  char buffer[40];
  strftime(buffer, sizeof(buffer), "%Y-%m-%d %H:%M:%S", &t);
  return String(buffer);
}

// Convert civil date (YYYY-MM-DD) to days since 1970-01-01 (Howard Hinnant algorithm)
long daysFromCivil(int y, unsigned m, unsigned d) {
  y -= (m <= 2);
  const long era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = (unsigned)(y - era * 400);
  const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + (long)doe - 719468;
}

// Fallback clock sync from backend ISO-8601 "server_time" (works even if UDP NTP 123 is blocked!)
bool syncTimeFromServerIso(const String& iso) {
  if (iso.length() < 19) return false;
  if (!isDigit(iso[0]) || iso[4] != '-' || iso[7] != '-' ||
      (iso[10] != 'T' && iso[10] != ' ') || iso[13] != ':' || iso[16] != ':') {
    return false;
  }

  int year  = iso.substring(0, 4).toInt();
  int month = iso.substring(5, 7).toInt();
  int day   = iso.substring(8, 10).toInt();
  int hour  = iso.substring(11, 13).toInt();
  int min   = iso.substring(14, 16).toInt();
  int sec   = iso.substring(17, 19).toInt();

  if (year < 2024 || month < 1 || month > 12 || day < 1 || day > 31 ||
      hour < 0 || hour > 23 || min < 0 || min > 59 || sec < 0 || sec > 59) {
    return false;
  }

  // Parse timezone offset suffix if present (e.g. "Z", "+00:00", "+05:30", "-04:00")
  long tzOffsetSeconds = 0;
  if (iso.length() >= 25 && (iso[19] == '+' || iso[19] == '-')) {
    int sign = (iso[19] == '+') ? 1 : -1;
    int offH = iso.substring(20, 22).toInt();
    int offM = iso.substring(23, 25).toInt();
    tzOffsetSeconds = sign * ((offH * 3600L) + (offM * 60L));
  }

  long days = daysFromCivil(year, (unsigned)month, (unsigned)day);
  time_t localAsUtc = (time_t)(days * 86400LL + hour * 3600LL + min * 60LL + sec);
  time_t utcEpoch = localAsUtc - tzOffsetSeconds;

  if (utcEpoch < 1700000000) return false;

  time_t current = time(nullptr);
  // Update if unsynced or drifted by more than 60 seconds
  if (current < 1700000000 || labs((long)(utcEpoch - current)) > 60) {
    struct timeval tv;
    tv.tv_sec = utcEpoch;
    tv.tv_usec = 0;
    settimeofday(&tv, nullptr);
    Serial.printf("[TIME] Fallback synced from Render server_time (%s) -> IST %s\n",
                  iso.c_str(), getFormattedTime().c_str());
  }
  return true;
}

String urlEncode(const String& value) {
  String encoded = "";
  const char* hex = "0123456789ABCDEF";
  for (unsigned int i = 0; i < value.length(); i++) {
    unsigned char c = value[i];
    if ((c >= 'a' && c <= 'z') ||
        (c >= 'A' && c <= 'Z') ||
        (c >= '0' && c <= '9') ||
        c == '-' || c == '_' || c == '.' || c == '~') {
      encoded += (char)c;
    } else {
      encoded += '%';
      encoded += hex[(c >> 4) & 0x0F];
      encoded += hex[c & 0x0F];
    }
  }
  return encoded;
}

// ============================================================================
// SOPHOS / CYBEROAM CAPTIVE PORTAL LOGIN & KEEPALIVE
// ============================================================================

String portalBaseUrl() {
  return String("https://") + PORTAL_HOST + ":" + String(PORTAL_PORT);
}

bool checkInternetAccess() {
  if (WiFi.status() != WL_CONNECTED) return false;

  WiFiClient client;
  HTTPClient http;
  http.setTimeout(5000);
  http.useHTTP10(true);

  if (!http.begin(client, "http://connectivitycheck.gstatic.com/generate_204")) {
    return false;
  }

  int code = http.GET();
  http.end();
  Serial.printf("[NET] Connectivity check HTTP %d\n", code);

  internetReady = (code == 204);
  return internetReady;
}

// Primary Sophos/Cyberoam XML API login (mode=191 -> /login.xml)
bool sophosXmlLogin() {
  WiFiClientSecure client;
  client.setInsecure(); // College portal uses a self-signed certificate

  HTTPClient https;
  https.setTimeout(10000);
  https.useHTTP10(true);

  String url = portalBaseUrl() + "/login.xml";
  String timestamp = String((unsigned long)time(nullptr) > 100000 ? (unsigned long)time(nullptr) : millis());
  String body =
    "mode=191&username=" + urlEncode(SOPHOS_USERNAME) +
    "&password=" + urlEncode(SOPHOS_PASSWORD) +
    "&a=" + timestamp +
    "&producttype=0";

  Serial.println("[SOPHOS] POST " + url);
  if (!https.begin(client, url)) {
    lastPortalStatus = "HTTPS begin failed";
    return false;
  }

  https.addHeader("Content-Type", "application/x-www-form-urlencoded");
  https.addHeader("User-Agent", "Mozilla/5.0");

  int code = https.POST(body);
  String resp = (code > 0) ? https.getString() : "";
  https.end();

  Serial.printf("[SOPHOS] /login.xml HTTP %d\n", code);
  if (code > 0 && resp.length() > 0) {
    String lower = resp;
    lower.toLowerCase();
    Serial.println("[SOPHOS] Response: " + resp.substring(0, 180));

    if (lower.indexOf("live") >= 0 || lower.indexOf("signed in") >= 0) {
      lastPortalStatus = "Signed in (Sophos XML)";
      return true;
    }
    if (lower.indexOf("maximum") >= 0) {
      lastPortalStatus = "Max login limit reached";
      return false;
    }
    if (lower.indexOf("incorrect") >= 0 || lower.indexOf("invalid") >= 0) {
      lastPortalStatus = "Invalid Sophos username/password";
      return false;
    }
  }

  lastPortalStatus = "XML login HTTP " + String(code);
  return false;
}

// Fallback legacy form POST to /httpclient.html
bool sophosFormFallbackLogin() {
  WiFiClientSecure client;
  client.setInsecure();

  HTTPClient https;
  https.setTimeout(10000);
  https.useHTTP10(true);

  String url = portalBaseUrl() + "/httpclient.html";
  String body =
    "username=" + urlEncode(SOPHOS_USERNAME) +
    "&password=" + urlEncode(SOPHOS_PASSWORD) +
    "&btnSubmit=Login";

  Serial.println("[SOPHOS] Fallback POST " + url);
  if (!https.begin(client, url)) {
    return false;
  }

  https.addHeader("Content-Type", "application/x-www-form-urlencoded");
  https.addHeader("User-Agent", "Mozilla/5.0");

  int code = https.POST(body);
  String resp = (code > 0) ? https.getString() : "";
  https.end();

  Serial.printf("[SOPHOS] /httpclient.html HTTP %d\n", code);
  String lower = resp;
  lower.toLowerCase();
  return (lower.indexOf("logout") >= 0 ||
          lower.indexOf("logged") >= 0 ||
          lower.indexOf("success") >= 0 ||
          lower.indexOf("live") >= 0);
}

bool ensureSophosLogin() {
  if (WiFi.status() != WL_CONNECTED) return false;

  if (!ENABLE_SOPHOS_LOGIN) {
    sophosLoggedIn = false;
    return checkInternetAccess();
  }

  if (strcmp(SOPHOS_USERNAME, "YOUR_SOPHOS_USERNAME") == 0) {
    lastPortalStatus = "Set SOPHOS_USERNAME in sketch";
    Serial.println("[SOPHOS] Skipping login — placeholder credentials");
    return checkInternetAccess();
  }

  // If internet already works (e.g. session still active), skip re-login
  if (checkInternetAccess()) {
    sophosLoggedIn = true;
    lastPortalStatus = "Internet active";
    if (!ntpConfigured) startNTP();
    return true;
  }

  bool ok = sophosXmlLogin();
  if (!ok) {
    ok = sophosFormFallbackLogin();
  }

  delay(1200);
  if (checkInternetAccess()) {
    sophosLoggedIn = true;
    lastPortalStatus = "Logged in & online";
    Serial.println("[SOPHOS] SUCCESS — Internet is now active!");
    startNTP(); // Re-sync NTP now that Sophos allows outbound traffic
    lastKeepaliveAt = millis();
    return true;
  }

  sophosLoggedIn = ok;
  if (ok) {
    Serial.println("[SOPHOS] Login accepted; waiting for internet check.");
    startNTP();
  } else {
    Serial.println("[SOPHOS] Login failed: " + lastPortalStatus);
  }
  return ok;
}

void sendSophosKeepalive() {
  if (!ENABLE_SOPHOS_LOGIN || WiFi.status() != WL_CONNECTED) return;
  if (strcmp(SOPHOS_USERNAME, "YOUR_SOPHOS_USERNAME") == 0) return;

  WiFiClientSecure client;
  client.setInsecure();

  HTTPClient https;
  https.setTimeout(6000);
  https.useHTTP10(true);

  String timestamp = String((unsigned long)time(nullptr) > 100000 ? (unsigned long)time(nullptr) : millis());
  String url =
    portalBaseUrl() + "/live?mode=192&username=" +
    urlEncode(SOPHOS_USERNAME) + "&a=" + timestamp + "&producttype=0";

  if (!https.begin(client, url)) return;
  int code = https.GET();
  String resp = (code > 0) ? https.getString() : "";
  https.end();

  String lower = resp;
  lower.toLowerCase();
  if (code == 200 && lower.indexOf("ack") >= 0) {
    sophosLoggedIn = true;
    lastPortalStatus = "Keepalive OK";
    Serial.println("[SOPHOS] Keepalive ACK");
  } else {
    Serial.printf("[SOPHOS] Keepalive HTTP %d — will re-login\n", code);
    ensureSophosLogin();
  }
}

// ============================================================================
// EEPROM STORAGE
// ============================================================================

void saveSchedule() {
  data.magic = MAGIC;
  EEPROM.put(0, data);
  EEPROM.commit();
}

void loadSchedule() {
  EEPROM.get(0, data);

  if (data.magic != MAGIC || data.count > MAX_SCHEDULES) {
    memset(&data, 0, sizeof(data));
    data.magic = MAGIC;
    data.count = 0;
    data.scheduleVersion = 0;
    saveSchedule();
    Serial.println("[EEPROM] Initialized empty schedule store");
  } else {
    Serial.printf("[EEPROM] Loaded %u schedules (version v%u)\n",
                  data.count, data.scheduleVersion);
  }
}

void clearScheduleData() {
  data.count = 0;
  data.scheduleVersion = 0;
  memset(data.items, 0, sizeof(data.items));
  lastTriggeredKey = "";
  saveSchedule();
  Serial.println("[SCHEDULE] Cleared all stored schedules");
}

// ============================================================================
// JSON HELPERS (zero external dependencies)
// ============================================================================

String jsonEscape(const char* input) {
  String out;
  while (*input) {
    char c = *input++;
    if (c == '"' || c == '\\') out += '\\';
    if ((uint8_t)c >= 32) out += c;
  }
  return out;
}

int skipWhitespace(const String& s, int pos, int endPos) {
  while (pos < endPos) {
    char c = s[pos];
    if (c == ' ' || c == '\t' || c == '\r' || c == '\n') pos++;
    else break;
  }
  return pos;
}

int findMatchingDelim(const String& s, int openPos, char openChar, char closeChar) {
  int depth = 0;
  bool inString = false;
  bool escaped = false;
  int len = (int)s.length();

  for (int i = openPos; i < len; i++) {
    char c = s[i];
    if (escaped) { escaped = false; continue; }
    if (c == '\\' && inString) { escaped = true; continue; }
    if (c == '"') { inString = !inString; continue; }
    if (inString) continue;

    if (c == openChar) depth++;
    else if (c == closeChar) {
      depth--;
      if (depth == 0) return i;
    }
  }
  return -1;
}

int findKeyColon(const String& s, const char* key, int startPos, int endPos) {
  String needle = String("\"") + key + "\"";
  int len = (int)needle.length();
  bool inString = false;
  bool escaped = false;
  int depth = 0;

  for (int i = startPos; i < endPos; i++) {
    char c = s[i];
    if (escaped) { escaped = false; continue; }
    if (c == '\\' && inString) { escaped = true; continue; }
    if (!inString && depth == 0 && i + len <= endPos &&
        strncmp(s.c_str() + i, needle.c_str(), len) == 0) {
      int afterKey = skipWhitespace(s, i + len, endPos);
      if (afterKey < endPos && s[afterKey] == ':') {
        return skipWhitespace(s, afterKey + 1, endPos);
      }
    }
    if (c == '"') { inString = !inString; continue; }
    if (!inString) {
      if (c == '{' || c == '[') depth++;
      else if (c == '}' || c == ']') depth--;
    }
  }
  return -1;
}

bool extractJsonString(const String& s, const char* key, int startPos, int endPos, String& out) {
  int valPos = findKeyColon(s, key, startPos, endPos);
  if (valPos < 0 || valPos >= endPos || s[valPos] != '"') return false;

  out = "";
  bool escaped = false;
  for (int i = valPos + 1; i < endPos; i++) {
    char c = s[i];
    if (escaped) {
      if (c == '"' || c == '\\' || c == '/') out += c;
      else if (c == 'n' || c == 't') out += ' ';
      escaped = false;
      continue;
    }
    if (c == '\\') { escaped = true; continue; }
    if (c == '"') return true;
    out += c;
  }
  return false;
}

bool extractJsonInt(const String& s, const char* key, int startPos, int endPos, long& out) {
  int valPos = findKeyColon(s, key, startPos, endPos);
  if (valPos < 0 || valPos >= endPos) return false;

  bool neg = false;
  int i = valPos;
  if (s[i] == '-') { neg = true; i++; }
  if (i >= endPos || !isDigit(s[i])) return false;

  long val = 0;
  while (i < endPos && isDigit(s[i])) {
    val = val * 10 + (s[i] - '0');
    i++;
  }
  out = neg ? -val : val;
  return true;
}

bool extractJsonBool(const String& s, const char* key, int startPos, int endPos, bool& out) {
  int valPos = findKeyColon(s, key, startPos, endPos);
  if (valPos < 0 || valPos >= endPos) return false;
  if (strncmp(s.c_str() + valPos, "true", 4) == 0) { out = true; return true; }
  if (strncmp(s.c_str() + valPos, "false", 5) == 0) { out = false; return true; }
  return false;
}

bool isValidDayName(const String& day) {
  for (int i = 0; i < 7; i++) {
    if (day == dayNames[i]) return true;
  }
  return false;
}

bool isValidHHMM(const String& value) {
  if (value.length() != 5) return false;
  if (!isDigit(value[0]) || !isDigit(value[1]) || value[2] != ':' ||
      !isDigit(value[3]) || !isDigit(value[4])) return false;
  int hh = (value[0] - '0') * 10 + (value[1] - '0');
  int mm = (value[3] - '0') * 10 + (value[4] - '0');
  return hh >= 0 && hh <= 23 && mm >= 0 && mm <= 59;
}

bool parseAndSaveScheduleJSON(const String& body, long versionOverride, String& errorOut) {
  int rootStart = skipWhitespace(body, 0, (int)body.length());
  if (rootStart >= (int)body.length() || body[rootStart] != '{') {
    errorOut = "Invalid JSON object";
    return false;
  }
  int rootEnd = findMatchingDelim(body, rootStart, '{', '}');
  if (rootEnd < 0) {
    errorOut = "Unclosed JSON object";
    return false;
  }

  String triggerMode;
  if (extractJsonString(body, "trigger_mode", rootStart + 1, rootEnd, triggerMode)) {
    triggerMode.trim();
    triggerMode.toUpperCase();
    if (triggerMode != "END_TIME_ONLY") {
      errorOut = "Only END_TIME_ONLY trigger_mode is supported";
      return false;
    }
  }

  long parsedVersion = versionOverride;
  if (parsedVersion < 0) {
    if (!extractJsonInt(body, "schedule_version", rootStart + 1, rootEnd, parsedVersion)) {
      extractJsonInt(body, "version", rootStart + 1, rootEnd, parsedVersion);
    }
  }

  int arrPos = findKeyColon(body, "items", rootStart + 1, rootEnd);
  if (arrPos < 0 || body[arrPos] != '[') {
    errorOut = "Missing items array";
    return false;
  }
  int arrEnd = findMatchingDelim(body, arrPos, '[', ']');
  if (arrEnd < 0) {
    errorOut = "Unclosed items array";
    return false;
  }

  static Schedule temp[MAX_SCHEDULES];
  memset(temp, 0, sizeof(temp));
  uint16_t count = 0;

  int pos = arrPos + 1;
  while (pos < arrEnd) {
    pos = skipWhitespace(body, pos, arrEnd);
    if (pos >= arrEnd) break;
    if (body[pos] == ',') { pos++; continue; }
    if (body[pos] != '{') {
      errorOut = "Expected schedule item object";
      return false;
    }
    int objEnd = findMatchingDelim(body, pos, '{', '}');
    if (objEnd < 0 || objEnd > arrEnd) {
      errorOut = "Unclosed schedule item object";
      return false;
    }

    String day, period, start, end, label, tone;
    extractJsonString(body, "day", pos + 1, objEnd, day);
    if (!extractJsonString(body, "period", pos + 1, objEnd, period)) {
      long pNum = 0;
      if (extractJsonInt(body, "period", pos + 1, objEnd, pNum)) period = String(pNum);
    }
    extractJsonString(body, "start", pos + 1, objEnd, start);
    extractJsonString(body, "end", pos + 1, objEnd, end);
    extractJsonString(body, "label", pos + 1, objEnd, label);
    extractJsonString(body, "tone", pos + 1, objEnd, tone);

    day.trim(); day.toUpperCase();
    period.trim(); start.trim(); end.trim(); label.trim(); tone.trim();

    if (!isValidDayName(day) || period.length() == 0 ||
        !isValidHHMM(start) || !isValidHHMM(end)) {
      errorOut = String("Invalid schedule row at index ") + count;
      return false;
    }

    if (count >= MAX_SCHEDULES) {
      errorOut = "Schedule exceeds MAX_SCHEDULES (50)";
      return false;
    }

    Schedule &s = temp[count];
    strlcpy(s.day, day.c_str(), sizeof(s.day));
    strlcpy(s.period, period.c_str(), sizeof(s.period));
    strlcpy(s.start, start.c_str(), sizeof(s.start));
    strlcpy(s.end, end.c_str(), sizeof(s.end));
    strlcpy(s.label, label.length() ? label.c_str() : "Period", sizeof(s.label));
    strlcpy(s.tone, tone.length() ? tone.c_str() : "Short Ring", sizeof(s.tone));
    count++;

    pos = objEnd + 1;
  }

  if (count == 0) {
    errorOut = "Schedule items array is empty";
    return false;
  }

  memcpy(data.items, temp, sizeof(temp));
  data.count = count;
  if (parsedVersion >= 0) data.scheduleVersion = (uint16_t)parsedVersion;
  else data.scheduleVersion++;
  saveSchedule();

  Serial.printf("[SCHEDULE] Saved %u items (version v%u)\n",
                data.count, data.scheduleVersion);
  struct tm nowTm;
  if (getValidTime(nowTm)) {
    const char* todayName = dayNames[nowTm.tm_wday];
    Serial.printf("[SCHEDULE] Today (%s) end times:", todayName);
    for (int i = 0; i < data.count; i++) {
      if (strcmp(data.items[i].day, todayName) == 0) {
        Serial.printf(" %s", data.items[i].end);
      }
    }
    Serial.println();
  }
  return true;
}

// ============================================================================
// LOCAL HTTP SERVER HANDLERS (Direct LAN Mode)
// ============================================================================

void sendStatus() {
  struct tm t;
  bool timeValid = getValidTime(t);

  String json = "{";
  json += "\"device\":\"ChronoForge ESP8266\",";
  json += "\"firmware\":\"" + String(FIRMWARE_VERSION) + "\",";
  json += "\"wifi\":\"" + String(WiFi.status() == WL_CONNECTED ? "connected" : "disconnected") + "\",";
  json += "\"ip\":\"" + WiFi.localIP().toString() + "\",";
  json += "\"rssi\":" + String(WiFi.RSSI()) + ",";
  json += "\"sophos_logged_in\":" + String(sophosLoggedIn ? "true" : "false") + ",";
  json += "\"internet_ready\":" + String(internetReady ? "true" : "false") + ",";
  json += "\"portal_status\":\"" + jsonEscape(lastPortalStatus.c_str()) + "\",";
  json += "\"bell_active\":" + String(bellActive ? "true" : "false") + ",";
  json += "\"time_valid\":" + String(timeValid ? "true" : "false") + ",";
  json += "\"schedule_count\":" + String(data.count) + ",";
  json += "\"schedule_version\":" + String(data.scheduleVersion) + ",";
  json += "\"cloud_sync\":" + String(ENABLE_CLOUD_SYNC ? "true" : "false") + ",";
  json += "\"last_cloud_sync\":\"" + lastCloudSyncAt + "\"";
  json += "}";

  server.send(200, "application/json", json);
}

void handleTime() {
  String formatted = getFormattedTime();
  if (formatted.length() == 0) {
    server.send(503, "application/json", "{\"error\":\"Time not synchronized\"}");
    return;
  }
  server.send(200, "application/json", String("{\"time\":\"") + formatted + "\"}");
}

void handleScheduleGet() {
  String json = "{\"trigger_mode\":\"END_TIME_ONLY\",";
  json += "\"schedule_version\":" + String(data.scheduleVersion) + ",";
  json += "\"items\":[";
  for (int i = 0; i < data.count; i++) {
    if (i) json += ",";
    Schedule &s = data.items[i];
    json += "{\"day\":\"" + String(s.day) + "\",";
    json += "\"period\":\"" + String(s.period) + "\",";
    json += "\"start\":\"" + String(s.start) + "\",";
    json += "\"end\":\"" + String(s.end) + "\",";
    json += "\"label\":\"" + jsonEscape(s.label) + "\",";
    json += "\"tone\":\"" + jsonEscape(s.tone) + "\"}";
  }
  json += "]}";
  server.send(200, "application/json", json);
}

void handleSchedulePost() {
  if (!server.hasArg("plain")) {
    server.send(400, "application/json", "{\"success\":false,\"error\":\"Empty request body\"}");
    return;
  }

  String errorMsg;
  if (!parseAndSaveScheduleJSON(server.arg("plain"), -1, errorMsg)) {
    server.send(400, "application/json",
                "{\"success\":false,\"error\":\"" + jsonEscape(errorMsg.c_str()) + "\"}");
    return;
  }

  String resp = "{\"success\":true,\"acknowledged\":true,";
  resp += "\"message\":\"Schedule saved on ESP8266\",";
  resp += "\"schedule_count\":" + String(data.count) + ",";
  resp += "\"schedule_version\":" + String(data.scheduleVersion) + "}";
  server.send(200, "application/json", resp);
}

void handleBellTest() {
  if (WiFi.status() != WL_CONNECTED) {
    server.send(503, "application/json", "{\"success\":false,\"error\":\"Wi-Fi disconnected\"}");
    return;
  }
  ringBell(TEST_BELL_RING_MS);
  server.send(200, "application/json",
              "{\"success\":true,\"duration_ms\":5000,\"message\":\"Bell ringing for 5 seconds\"}");
}

void handleScheduleClear() {
  clearScheduleData();
  server.send(200, "application/json",
              "{\"success\":true,\"schedule_count\":0,\"message\":\"Schedule cleared\"}");
}

void handlePortalLoginRoute() {
  bool ok = ensureSophosLogin();
  String resp = "{\"success\":" + String(ok ? "true" : "false") + ",";
  resp += "\"internet_ready\":" + String(internetReady ? "true" : "false") + ",";
  resp += "\"status\":\"" + jsonEscape(lastPortalStatus.c_str()) + "\"}";
  server.send(ok ? 200 : 502, "application/json", resp);
}

void setupRoutes() {
  server.on("/", HTTP_GET, []() {
    server.send(200, "text/plain",
      "ChronoForge ESP8266 v2.1 (Sophos) running. Endpoints: /status, /time, /schedule, /bell/test, /schedule/clear, /portal/login");
  });

  server.on("/status", HTTP_GET, sendStatus);
  server.on("/time", HTTP_GET, handleTime);
  server.on("/schedule", HTTP_GET, handleScheduleGet);
  server.on("/schedule", HTTP_POST, handleSchedulePost);
  server.on("/bell/test", HTTP_GET, handleBellTest);
  server.on("/bell/test", HTTP_POST, handleBellTest);
  server.on("/schedule/clear", HTTP_GET, handleScheduleClear);
  server.on("/schedule/clear", HTTP_POST, handleScheduleClear);
  server.on("/portal/login", HTTP_GET, handlePortalLoginRoute);
  server.on("/portal/login", HTTP_POST, handlePortalLoginRoute);

  server.begin();
}

// ============================================================================
// CLOUD POLLING CLIENT (Render HTTPS Mode)
// ============================================================================

bool isHttpsServer() {
  return strncmp(SERVER_BASE_URL, "https://", 8) == 0;
}

bool cloudHttpRequest(const String& method, const String& path,
                      const String& body, int& statusOut, String& responseOut) {
  if (!ENABLE_CLOUD_SYNC || WiFi.status() != WL_CONNECTED) return false;
  if (strstr(SERVER_BASE_URL, "YOUR-APP") != nullptr ||
      strcmp(DEVICE_API_KEY, "YOUR_DEVICE_API_KEY") == 0) {
    return false;
  }

  String base = String(SERVER_BASE_URL);
  base.trim();
  while (base.endsWith("/")) {
    base.remove(base.length() - 1);
  }
  String url = base + path;
  HTTPClient http;
  http.useHTTP10(true);
  http.setTimeout(7000);

  WiFiClient plainClient;
  WiFiClientSecure secureClient;

  bool begun = false;
  if (isHttpsServer()) {
    secureClient.setInsecure();
    begun = http.begin(secureClient, url);
  } else {
    begun = http.begin(plainClient, url);
  }

  if (!begun) {
    Serial.println("[CLOUD] HTTP begin failed");
    return false;
  }

  http.addHeader("X-Device-Key", DEVICE_API_KEY);
  http.addHeader("Content-Type", "application/json");

  statusOut = (method == "POST") ? http.POST(body) : http.GET();

  if (statusOut > 0) {
    responseOut = http.getString();
  } else {
    Serial.printf("[CLOUD] %s %s failed: %s\n",
                  method.c_str(), path.c_str(),
                  http.errorToString(statusOut).c_str());
    internetReady = false; // Trigger Sophos re-login check on next retry window
  }

  http.end();
  return statusOut > 0;
}

void sendCloudHeartbeat() {
  struct tm t;
  bool timeValid = getValidTime(t);
  String nowStr = getFormattedTime();

  String payload = "{";
  payload += "\"ip\":\"" + WiFi.localIP().toString() + "\",";
  payload += "\"firmware\":\"" + String(FIRMWARE_VERSION) + "\",";
  payload += "\"wifi\":\"connected\",";
  payload += "\"rssi\":" + String(WiFi.RSSI()) + ",";
  payload += "\"bell_active\":" + String(bellActive ? "true" : "false") + ",";
  payload += "\"time_valid\":" + String(timeValid ? "true" : "false") + ",";
  payload += "\"time\":\"" + nowStr + "\",";
  payload += "\"schedule_count\":" + String(data.count) + ",";
  payload += "\"schedule_version\":" + String(data.scheduleVersion);
  payload += "}";

  int code = 0;
  String resp;
  if (cloudHttpRequest("POST", "/api/device/heartbeat", payload, code, resp)) {
    if (code == 200) {
      lastCloudSyncAt = nowStr.length() ? nowStr : String(millis() / 1000) + "s";
      internetReady = true;
    } else {
      Serial.printf("[CLOUD] Heartbeat HTTP %d: %s\n", code, resp.c_str());
    }
  }
}

void sendCloudAck(bool success, long scheduleVersion, long commandId, const String& msg) {
  String payload = "{";
  payload += "\"success\":" + String(success ? "true" : "false") + ",";
  if (scheduleVersion >= 0) {
    payload += "\"schedule_version\":" + String(scheduleVersion) + ",";
    payload += "\"schedule_count\":" + String(data.count) + ",";
  }
  if (commandId >= 0) {
    payload += "\"command_id\":" + String(commandId) + ",";
  }
  payload += "\"message\":\"" + jsonEscape(msg.c_str()) + "\"";
  payload += "}";

  int code = 0;
  String resp;
  cloudHttpRequest("POST", "/api/device/ack", payload, code, resp);
}

void pollCloudSync() {
  String path = String("/api/device/sync?compact=1&version=") + String(data.scheduleVersion);
  int code = 0;
  String resp;

  if (!cloudHttpRequest("GET", path, "", code, resp)) return;
  if (code != 200) {
    Serial.printf("[CLOUD] Sync HTTP %d\n", code);
    return;
  }

  internetReady = true;

  int rootStart = skipWhitespace(resp, 0, (int)resp.length());
  if (rootStart >= (int)resp.length() || resp[rootStart] != '{') return;
  int rootEnd = findMatchingDelim(resp, rootStart, '{', '}');
  if (rootEnd < 0) return;

  // Fallback clock sync from Render server_time (fixes networks that block UDP NTP 123!)
  String serverTimeIso = "";
  if (extractJsonString(resp, "server_time", rootStart + 1, rootEnd, serverTimeIso)) {
    if (!ntpConfigured) startNTP();
    syncTimeFromServerIso(serverTimeIso);
  }

  String nowStr = getFormattedTime();
  lastCloudSyncAt = nowStr.length() ? nowStr : String(millis() / 1000) + "s";

  bool needsUpdate = false;
  extractJsonBool(resp, "needs_schedule_update", rootStart + 1, rootEnd, needsUpdate);
  if (needsUpdate) {
    long serverVersion = -1;
    extractJsonInt(resp, "schedule_version", rootStart + 1, rootEnd, serverVersion);

    // Fetch schedule ONE DAY at a time (~650 bytes each) instead of one 4.3KB TLS response!
    // This completely prevents ESP8266 BearSSL/heap exhaustion.
    const char* syncDays[] = {
      "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"
    };

    static Schedule tempAll[MAX_SCHEDULES];
    memset(tempAll, 0, sizeof(tempAll));
    uint16_t totalCount = 0;
    bool allOk = true;
    String errMsg = "";

    for (int d = 0; d < 6; d++) {
      String dayPath = String("/api/device/schedule/day/") + syncDays[d];
      int dayCode = 0;
      String dayResp = "";
      if (!cloudHttpRequest("GET", dayPath, "", dayCode, dayResp) || dayCode != 200) {
        allOk = false;
        errMsg = String("Failed fetching ") + syncDays[d] + " (HTTP " + dayCode + ")";
        Serial.printf("[SYNC] %s (free heap=%u)\n", errMsg.c_str(), ESP.getFreeHeap());
        break;
      }

      int dRootStart = skipWhitespace(dayResp, 0, (int)dayResp.length());
      int dRootEnd = (dRootStart < (int)dayResp.length() && dayResp[dRootStart] == '{')
                       ? findMatchingDelim(dayResp, dRootStart, '{', '}')
                       : -1;
      int dArrPos = (dRootEnd > dRootStart)
                      ? findKeyColon(dayResp, "items", dRootStart + 1, dRootEnd)
                      : -1;
      int dArrEnd = (dArrPos >= 0 && dayResp[dArrPos] == '[')
                      ? findMatchingDelim(dayResp, dArrPos, '[', ']')
                      : -1;

      if (dArrEnd < 0) {
        allOk = false;
        errMsg = String("Invalid JSON for ") + syncDays[d];
        Serial.println("[SYNC] " + errMsg);
        break;
      }

      int added = 0;
      int pos = dArrPos + 1;
      while (pos < dArrEnd) {
        pos = skipWhitespace(dayResp, pos, dArrEnd);
        if (pos >= dArrEnd) break;
        if (dayResp[pos] == ',') { pos++; continue; }
        if (dayResp[pos] != '{') { allOk = false; errMsg = "Bad item object"; break; }
        int objEnd = findMatchingDelim(dayResp, pos, '{', '}');
        if (objEnd < 0 || objEnd > dArrEnd) { allOk = false; errMsg = "Unclosed item"; break; }

        String day, period, start, end, label, tone;
        extractJsonString(dayResp, "day", pos + 1, objEnd, day);
        if (!extractJsonString(dayResp, "period", pos + 1, objEnd, period)) {
          long pNum = 0;
          if (extractJsonInt(dayResp, "period", pos + 1, objEnd, pNum)) period = String(pNum);
        }
        extractJsonString(dayResp, "start", pos + 1, objEnd, start);
        extractJsonString(dayResp, "end", pos + 1, objEnd, end);
        extractJsonString(dayResp, "label", pos + 1, objEnd, label);
        extractJsonString(dayResp, "tone", pos + 1, objEnd, tone);

        day.trim(); day.toUpperCase();
        period.trim(); start.trim(); end.trim(); label.trim(); tone.trim();

        if (!isValidDayName(day) || period.length() == 0 ||
            !isValidHHMM(start) || !isValidHHMM(end) ||
            totalCount >= MAX_SCHEDULES) {
          allOk = false;
          errMsg = String("Invalid row on ") + syncDays[d];
          break;
        }

        Schedule &s = tempAll[totalCount];
        strlcpy(s.day, day.c_str(), sizeof(s.day));
        strlcpy(s.period, period.c_str(), sizeof(s.period));
        strlcpy(s.start, start.c_str(), sizeof(s.start));
        strlcpy(s.end, end.c_str(), sizeof(s.end));
        strlcpy(s.label, label.length() ? label.c_str() : "Period", sizeof(s.label));
        strlcpy(s.tone, tone.length() ? tone.c_str() : "Short Ring", sizeof(s.tone));
        totalCount++;
        added++;
        pos = objEnd + 1;
      }

      if (!allOk) break;
      Serial.printf("[SYNC] %s: %d rows (total %u, heap=%u)\n",
                    syncDays[d], added, totalCount, ESP.getFreeHeap());
      yield();
    }

    if (allOk && totalCount > 0) {
      memcpy(data.items, tempAll, sizeof(tempAll));
      data.count = totalCount;
      data.scheduleVersion = (serverVersion >= 0) ? (uint16_t)serverVersion : (data.scheduleVersion + 1);
      saveSchedule();
      Serial.printf("[SCHEDULE] Saved %u items (version v%u)\n",
                    data.count, data.scheduleVersion);
      struct tm nowTm;
      if (getValidTime(nowTm)) {
        const char* todayName = dayNames[nowTm.tm_wday];
        Serial.printf("[SCHEDULE] Today (%s) end times:", todayName);
        for (int i = 0; i < data.count; i++) {
          if (strcmp(data.items[i].day, todayName) == 0) {
            Serial.printf(" %s", data.items[i].end);
          }
        }
        Serial.println();
      }
      sendCloudAck(true, data.scheduleVersion, -1,
                   String("Synced ") + data.count + " schedule rows");
    } else {
      if (!errMsg.length()) errMsg = "Empty schedule received";
      Serial.println("[SYNC] FAILED: " + errMsg);
      sendCloudAck(false, serverVersion, -1, errMsg);
    }
  }

  int cmdPos = findKeyColon(resp, "pending_command", rootStart + 1, rootEnd);
  if (cmdPos >= 0 && cmdPos < rootEnd && resp[cmdPos] == '{') {
    int cmdEnd = findMatchingDelim(resp, cmdPos, '{', '}');
    if (cmdEnd > cmdPos) {
      long cmdId = -1;
      String cmdType;
      extractJsonInt(resp, "id", cmdPos + 1, cmdEnd, cmdId);
      extractJsonString(resp, "type", cmdPos + 1, cmdEnd, cmdType);

      if (cmdId >= 0) {
        String cmdCreatedAt = "";
        extractJsonString(resp, "created_at", cmdPos + 1, cmdEnd, cmdCreatedAt);
        // Combine id + created_at so Render free-tier DB resets never collide
        String cmdKey = String(cmdId) + "@" + cmdCreatedAt;

        if (cmdType == "bell_test") {
          if (cmdKey != lastExecutedCmdKey && !bellActive) {
            long durMs = TEST_BELL_RING_MS;
            int payloadPos = findKeyColon(resp, "payload", cmdPos + 1, cmdEnd);
            if (payloadPos >= 0 && payloadPos < cmdEnd && resp[payloadPos] == '{') {
              int payloadEnd = findMatchingDelim(resp, payloadPos, '{', '}');
              if (payloadEnd > payloadPos) {
                long serverDur = 0;
                if (extractJsonInt(resp, "duration_ms", payloadPos + 1, payloadEnd, serverDur)) {
                  if (serverDur >= 1000 && serverDur <= 15000) durMs = serverDur;
                }
              }
            }
            lastExecutedCmdKey = cmdKey;
            pendingBellAckCmdId = cmdId;
            pendingBellAckDurationMs = (unsigned long)durMs;
            Serial.printf("[CMD] Executing bell_test #%ld (%ld ms)\n", cmdId, durMs);
            // Start bell IMMEDIATELY — send ACK after relay turns OFF
            // so blocking HTTPS never delays relay shutoff!
            ringBell((unsigned long)durMs);
          } else if (cmdKey == lastExecutedCmdKey && !bellActive && pendingBellAckCmdId < 0) {
            // Unstick any command whose previous ACK failed over the network
            sendCloudAck(true, -1, cmdId, "Bell test already executed");
          }
          return;
        } else if (cmdType == "clear_schedule") {
          if (cmdKey != lastExecutedCmdKey) {
            lastExecutedCmdKey = cmdKey;
            clearScheduleData();
          }
          sendCloudAck(true, -1, cmdId, "Schedule cleared from EEPROM");
        } else {
          sendCloudAck(false, -1, cmdId, String("Unknown command: ") + cmdType);
        }
      }
    }
  }
}

// ============================================================================
// AUTOMATIC SCHEDULE CHECK (END_TIME_ONLY)
// ============================================================================

void checkAutomaticSchedule() {
  if (WiFi.status() != WL_CONNECTED) {
    relayOff();
    return;
  }

  struct tm t;
  if (!getValidTime(t)) return;

  char today[12];
  strlcpy(today, dayNames[t.tm_wday], sizeof(today));

  char hhmm[6];
  strftime(hhmm, sizeof(hhmm), "%H:%M", &t);

  for (int i = 0; i < data.count; i++) {
    Schedule &s = data.items[i];

    if (strcmp(s.day, today) != 0) continue;
    if (strcmp(s.end, hhmm) != 0) continue;

    char key[48];
    snprintf(key, sizeof(key), "%s-%s-%s", today, s.period, hhmm);

    if (lastTriggeredKey == String(key)) continue;

    lastTriggeredKey = key;
    Serial.printf("[AUTO] Ringing 10s for %s Period %s (END %s)\n", today, s.period, s.end);
    ringBell(BELL_RING_MS);
    break;
  }
}

// ============================================================================
// SETUP & LOOP
// ============================================================================

void setup() {
  Serial.begin(115200);
  delay(250);

  pinMode(RELAY_PIN, OUTPUT);
  relayOff();

  EEPROM.begin(EEPROM_SIZE);
  loadSchedule();

  // Always configure IST timezone (UTC+5:30) right away so server_time fallback formats in IST
  startNTP();

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  Serial.print("[WIFI] Connecting");
  unsigned long started = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - started < 25000UL) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("[WIFI] Connected. IP: ");
    Serial.println(WiFi.localIP());

    // Login to college Sophos portal BEFORE starting NTP & Render sync
    ensureSophosLogin();
    lastPortalAttempt = millis();
    lastKeepaliveAt = millis();

    if (!ntpConfigured) {
      startNTP();
    }
  } else {
    Serial.println("[WIFI] Not connected yet — will keep retrying.");
  }

  setupRoutes();

  if (ENABLE_CLOUD_SYNC && WiFi.status() == WL_CONNECTED && internetReady) {
    sendCloudHeartbeat();
    lastHeartbeatAt = millis();
    lastSyncAt = millis();
  }
}

void loop() {
  server.handleClient();

  // Always turn relay OFF on exact millisecond BEFORE any network call
  if (bellActive && millis() - bellStartedAt >= activeBellDurationMs) {
    relayOff();
    Serial.println("[BELL] Relay OFF");
    if (pendingBellAckCmdId >= 0) {
      long ackId = pendingBellAckCmdId;
      unsigned long durSec = pendingBellAckDurationMs / 1000UL;
      pendingBellAckCmdId = -1;
      pendingBellAckDurationMs = 0;
      sendCloudAck(true, -1, ackId, String("Bell rang for ") + durSec + " seconds");
    }
  }

  if (WiFi.status() != WL_CONNECTED) {
    relayOff();
    sophosLoggedIn = false;
    internetReady = false;

    if (millis() - lastWiFiAttempt > WIFI_RETRY_MS) {
      lastWiFiAttempt = millis();
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
  } else if (!bellActive) {
    // Pause blocking HTTPS calls while the bell is ringing so shutoff is EXACT!

    // Re-login to Sophos automatically if internet drops
    if (!internetReady && ENABLE_SOPHOS_LOGIN &&
        millis() - lastPortalAttempt >= PORTAL_RETRY_INTERVAL_MS) {
      lastPortalAttempt = millis();
      ensureSophosLogin();
    }

    // Keep Sophos session alive so it doesn't log the ESP8266 out
    if (ENABLE_SOPHOS_LOGIN && internetReady &&
        millis() - lastKeepaliveAt >= SOPHOS_KEEPALIVE_MS) {
      lastKeepaliveAt = millis();
      sendSophosKeepalive();
    }

    // Cloud polling sync to Render
    if (ENABLE_CLOUD_SYNC && internetReady) {
      if (millis() - lastHeartbeatAt >= HEARTBEAT_INTERVAL_MS) {
        lastHeartbeatAt = millis();
        sendCloudHeartbeat();
      }
      if (millis() - lastSyncAt >= SYNC_INTERVAL_MS) {
        lastSyncAt = millis();
        pollCloudSync();
      }
    }
  }

  if (millis() - lastScheduleCheck >= 500UL) {
    lastScheduleCheck = millis();
    checkAutomaticSchedule();
  }

  static unsigned long lastDiagPrint = 0;
  if (millis() - lastDiagPrint >= 30000UL) {
    lastDiagPrint = millis();
    struct tm t;
    bool tOk = getValidTime(t);
    Serial.printf("[DIAG] WiFi=%d Net=%d Time=%s Schedules=%u Ver=v%u Bell=%d\n",
                  WiFi.status() == WL_CONNECTED ? 1 : 0,
                  internetReady ? 1 : 0,
                  tOk ? getFormattedTime().c_str() : "UNSYNCED",
                  data.count,
                  data.scheduleVersion,
                  bellActive ? 1 : 0);
  }

  yield();
}
