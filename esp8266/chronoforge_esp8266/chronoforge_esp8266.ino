/*
  CHRONOFORGE - ESP8266 NODEMCU
  Automatic Institutional Bell System (Dual-Mode: Direct LAN + Cloud Polling)

  Features:
  - Wi-Fi connection with auto-reconnect
  - India Standard Time (UTC+5:30) using NTP
  - Automatic bell at scheduled END time only
  - Manual bell test: 10 seconds (non-blocking)
  - Local HTTP API: /, /status, /time, /schedule (GET/POST),
    /bell/test (GET/POST), /schedule/clear (GET/POST)
  - Zero-dependency JSON parser for POST /schedule and Cloud Sync
  - EEPROM persistence (survives reboot, up to 50 rows)
  - Cloud Polling over HTTPS to Render (works from any Wi-Fi / behind NAT)
  - Relay OFF immediately when Wi-Fi disconnects

  SECURITY NOTE:
  Never commit real Wi-Fi passwords, API keys, or captive portal passwords
  to a public repository. Replace the placeholders below locally in Arduino IDE.

  CAPTIVE PORTAL NOTE:
  College Sophos/Cyberoam captive portal login is not enabled in this firmware
  until your college's exact login endpoint and form fields are confirmed.
*/

#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <ESP8266HTTPClient.h>
#include <WiFiClient.h>
#include <WiFiClientSecure.h>
#include <EEPROM.h>
#include <time.h>

// ============================================================================
// CONFIGURATION — Edit these locally before flashing
// ============================================================================

const char* WIFI_SSID     = "YOUR_WIFI_SSID";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";

// Set to true when your website is published on Render (Cloud Polling Mode).
// Local LAN endpoints (/status, /schedule, /bell/test) stay active either way!
const bool ENABLE_CLOUD_SYNC = true;

// Your published Render URL (no trailing slash)
// Example: "https://chronoforge-bell.onrender.com"
const char* SERVER_BASE_URL = "https://YOUR-APP.onrender.com";

// Copy the Device API Key from Dashboard -> Settings (or Render DEVICE_API_KEY env var)
const char* DEVICE_API_KEY  = "YOUR_DEVICE_API_KEY";

const unsigned long SYNC_INTERVAL_MS      = 10000UL; // Poll for schedules/commands every 10s
const unsigned long HEARTBEAT_INTERVAL_MS = 30000UL; // Send status heartbeat every 30s
const unsigned long WIFI_RETRY_MS         = 15000UL;

#define RELAY_PIN     D1
#define BELL_RING_MS  10000UL
#define EEPROM_SIZE   4096
#define MAX_SCHEDULES 50

const char* FIRMWARE_VERSION = "ChronoForge ESP8266 v2.0";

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
String lastTriggeredKey = "";
String lastCloudSyncAt = "";

unsigned long lastWiFiAttempt = 0;
unsigned long lastScheduleCheck = 0;
unsigned long lastSyncAt = 0;
unsigned long lastHeartbeatAt = 0;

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

void ringBell() {
  if (WiFi.status() != WL_CONNECTED) {
    relayOff();
    return;
  }

  digitalWrite(RELAY_PIN, LOW); // Relay ON
  bellActive = true;
  bellStartedAt = millis();
  Serial.println("[BELL] Relay ON (10 seconds)");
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
    if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
      pos++;
    } else {
      break;
    }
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
    if (escaped) {
      escaped = false;
      continue;
    }
    if (c == '\\' && inString) {
      escaped = true;
      continue;
    }
    if (c == '"') {
      inString = !inString;
      continue;
    }
    if (inString) continue;

    if (c == openChar) {
      depth++;
    } else if (c == closeChar) {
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
    if (escaped) {
      escaped = false;
      continue;
    }
    if (c == '\\' && inString) {
      escaped = true;
      continue;
    }
    if (!inString && depth == 0 && i + len <= endPos &&
        strncmp(s.c_str() + i, needle.c_str(), len) == 0) {
      int afterKey = skipWhitespace(s, i + len, endPos);
      if (afterKey < endPos && s[afterKey] == ':') {
        return skipWhitespace(s, afterKey + 1, endPos);
      }
    }
    if (c == '"') {
      inString = !inString;
      continue;
    }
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
      else if (c == 'n') out += ' ';
      else if (c == 't') out += ' ';
      escaped = false;
      continue;
    }
    if (c == '\\') {
      escaped = true;
      continue;
    }
    if (c == '"') {
      return true;
    }
    out += c;
  }
  return false;
}

bool extractJsonInt(const String& s, const char* key, int startPos, int endPos, long& out) {
  int valPos = findKeyColon(s, key, startPos, endPos);
  if (valPos < 0 || valPos >= endPos) return false;

  bool neg = false;
  int i = valPos;
  if (s[i] == '-') {
    neg = true;
    i++;
  }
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
  if (strncmp(s.c_str() + valPos, "true", 4) == 0) {
    out = true;
    return true;
  }
  if (strncmp(s.c_str() + valPos, "false", 5) == 0) {
    out = false;
    return true;
  }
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

// Parses {"trigger_mode":"END_TIME_ONLY","version":N,"items":[...]}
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
    if (body[pos] == ',') {
      pos++;
      continue;
    }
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
      if (extractJsonInt(body, "period", pos + 1, objEnd, pNum)) {
        period = String(pNum);
      }
    }
    extractJsonString(body, "start", pos + 1, objEnd, start);
    extractJsonString(body, "end", pos + 1, objEnd, end);
    extractJsonString(body, "label", pos + 1, objEnd, label);
    extractJsonString(body, "tone", pos + 1, objEnd, tone);

    day.trim();
    day.toUpperCase();
    period.trim();
    start.trim();
    end.trim();
    label.trim();
    tone.trim();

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

  // Commit atomically after validation succeeds
  memcpy(data.items, temp, sizeof(temp));
  data.count = count;
  if (parsedVersion >= 0) {
    data.scheduleVersion = (uint16_t)parsedVersion;
  } else {
    data.scheduleVersion++;
  }
  saveSchedule();

  Serial.printf("[SCHEDULE] Saved %u items (version v%u)\n",
                data.count, data.scheduleVersion);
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
  json += "\"wifi\":\"";
  json += (WiFi.status() == WL_CONNECTED ? "connected" : "disconnected");
  json += "\",";
  json += "\"ip\":\"" + WiFi.localIP().toString() + "\",";
  json += "\"rssi\":" + String(WiFi.RSSI()) + ",";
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
    server.send(503, "application/json",
                "{\"error\":\"Time not synchronized\"}");
    return;
  }
  server.send(200, "application/json",
              String("{\"time\":\"") + formatted + "\"}");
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
    server.send(400, "application/json",
                "{\"success\":false,\"error\":\"Empty request body\"}");
    return;
  }

  String body = server.arg("plain");
  String errorMsg;

  if (!parseAndSaveScheduleJSON(body, -1, errorMsg)) {
    String resp = "{\"success\":false,\"error\":\"" + jsonEscape(errorMsg.c_str()) + "\"}";
    server.send(400, "application/json", resp);
    return;
  }

  String resp = "{";
  resp += "\"success\":true,";
  resp += "\"acknowledged\":true,";
  resp += "\"message\":\"Schedule saved on ESP8266\",";
  resp += "\"schedule_count\":" + String(data.count) + ",";
  resp += "\"schedule_version\":" + String(data.scheduleVersion);
  resp += "}";
  server.send(200, "application/json", resp);
}

void handleBellTest() {
  if (WiFi.status() != WL_CONNECTED) {
    server.send(503, "application/json",
                "{\"success\":false,\"error\":\"Wi-Fi disconnected\"}");
    return;
  }

  ringBell();
  server.send(200, "application/json",
              "{\"success\":true,\"duration_ms\":10000,\"message\":\"Bell ringing for 10 seconds\"}");
}

void handleScheduleClear() {
  clearScheduleData();
  server.send(200, "application/json",
              "{\"success\":true,\"schedule_count\":0,\"message\":\"Schedule cleared\"}");
}

void setupRoutes() {
  server.on("/", HTTP_GET, []() {
    server.send(200, "text/plain",
      "ChronoForge ESP8266 v2.0 is running. Endpoints: /status, /time, /schedule, /bell/test, /schedule/clear");
  });

  server.on("/status", HTTP_GET, sendStatus);
  server.on("/time", HTTP_GET, handleTime);
  server.on("/schedule", HTTP_GET, handleScheduleGet);
  server.on("/schedule", HTTP_POST, handleSchedulePost);
  server.on("/bell/test", HTTP_GET, handleBellTest);
  server.on("/bell/test", HTTP_POST, handleBellTest);
  server.on("/schedule/clear", HTTP_GET, handleScheduleClear);
  server.on("/schedule/clear", HTTP_POST, handleScheduleClear);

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

  String url = String(SERVER_BASE_URL) + path;
  HTTPClient http;
  http.useHTTP10(true);
  http.setTimeout(6000);

  WiFiClient plainClient;
  WiFiClientSecure secureClient;

  bool begun = false;
  if (isHttpsServer()) {
    // Note: For strict certificate pinning on production deployments, replace
    // setInsecure() with secureClient.setTrustAnchors(&cert) using Render's CA.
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

  if (method == "POST") {
    statusOut = http.POST(body);
  } else {
    statusOut = http.GET();
  }

  if (statusOut > 0) {
    responseOut = http.getString();
  } else {
    Serial.printf("[CLOUD] %s %s failed: %s\n",
                  method.c_str(), path.c_str(),
                  http.errorToString(statusOut).c_str());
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
  String path = String("/api/device/sync?version=") + String(data.scheduleVersion);
  int code = 0;
  String resp;

  if (!cloudHttpRequest("GET", path, "", code, resp)) return;
  if (code != 200) {
    Serial.printf("[CLOUD] Sync HTTP %d\n", code);
    return;
  }

  String nowStr = getFormattedTime();
  lastCloudSyncAt = nowStr.length() ? nowStr : String(millis() / 1000) + "s";

  int rootStart = skipWhitespace(resp, 0, (int)resp.length());
  if (rootStart >= (int)resp.length() || resp[rootStart] != '{') return;
  int rootEnd = findMatchingDelim(resp, rootStart, '{', '}');
  if (rootEnd < 0) return;

  // 1) Check if a new schedule version is waiting
  bool needsUpdate = false;
  extractJsonBool(resp, "needs_schedule_update", rootStart + 1, rootEnd, needsUpdate);
  if (needsUpdate) {
    long serverVersion = -1;
    extractJsonInt(resp, "schedule_version", rootStart + 1, rootEnd, serverVersion);
    String err;
    if (parseAndSaveScheduleJSON(resp, serverVersion, err)) {
      sendCloudAck(true, data.scheduleVersion, -1,
                   String("Synced ") + data.count + " schedule rows");
    } else {
      Serial.printf("[CLOUD] Schedule parse failed: %s\n", err.c_str());
      sendCloudAck(false, serverVersion, -1, err);
    }
  }

  // 2) Check for pending command (bell_test / clear_schedule)
  int cmdPos = findKeyColon(resp, "pending_command", rootStart + 1, rootEnd);
  if (cmdPos >= 0 && cmdPos < rootEnd && resp[cmdPos] == '{') {
    int cmdEnd = findMatchingDelim(resp, cmdPos, '{', '}');
    if (cmdEnd > cmdPos) {
      long cmdId = -1;
      String cmdType;
      extractJsonInt(resp, "id", cmdPos + 1, cmdEnd, cmdId);
      extractJsonString(resp, "type", cmdPos + 1, cmdEnd, cmdType);

      if (cmdId >= 0) {
        if (cmdType == "bell_test") {
          ringBell();
          sendCloudAck(true, -1, cmdId, "Bell ringing for 10 seconds");
        } else if (cmdType == "clear_schedule") {
          clearScheduleData();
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
    Serial.printf("[AUTO] Ringing for %s Period %s (%s)\n", today, s.period, s.end);
    ringBell();
    break;
  }
}

// ============================================================================
// SETUP & LOOP
// ============================================================================

void setup() {
  Serial.begin(115200);
  delay(200);

  pinMode(RELAY_PIN, OUTPUT);
  relayOff();

  EEPROM.begin(EEPROM_SIZE);
  loadSchedule();

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  Serial.print("[WIFI] Connecting");
  unsigned long started = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - started < 20000UL) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("[WIFI] Connected. IP: ");
    Serial.println(WiFi.localIP());

    // India Standard Time: UTC +5:30
    configTime(19800, 0,
               "pool.ntp.org",
               "time.nist.gov",
               "time.google.com");
  } else {
    Serial.println("[WIFI] Not connected yet — will keep retrying.");
  }

  setupRoutes();

  if (ENABLE_CLOUD_SYNC && WiFi.status() == WL_CONNECTED) {
    sendCloudHeartbeat();
    lastHeartbeatAt = millis();
    lastSyncAt = millis();
  }
}

void loop() {
  server.handleClient();

  if (WiFi.status() != WL_CONNECTED) {
    relayOff();

    if (millis() - lastWiFiAttempt > WIFI_RETRY_MS) {
      lastWiFiAttempt = millis();
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
  } else if (ENABLE_CLOUD_SYNC) {
    if (millis() - lastHeartbeatAt >= HEARTBEAT_INTERVAL_MS) {
      lastHeartbeatAt = millis();
      sendCloudHeartbeat();
    }
    if (millis() - lastSyncAt >= SYNC_INTERVAL_MS) {
      lastSyncAt = millis();
      pollCloudSync();
    }
  }

  if (bellActive && millis() - bellStartedAt >= BELL_RING_MS) {
    relayOff();
    Serial.println("[BELL] Relay OFF");
  }

  if (millis() - lastScheduleCheck >= 500UL) {
    lastScheduleCheck = millis();
    checkAutomaticSchedule();
  }

  yield();
}
