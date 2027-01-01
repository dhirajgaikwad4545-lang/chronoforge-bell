/* ==========================================================================
   CHRONOFORGE — COMPLETE FRONTEND APPLICATION
   ==========================================================================
   IMPORTANT:

   1. UI TIME FORMAT = 12 HOUR
      Example:
      08:00 AM
      01:00 PM
      05:30 PM

   2. BACKEND TIME FORMAT = 24 HOUR
      Example:
      08:00
      13:00
      17:30

   3. NEXT BELL = END TIME
      Example:
      Start = 01:00 PM
      End   = 01:45 PM

      Next Bell = 01:45 PM

   4. ESP32 is responsible for actually operating the bell.
========================================================================== */


/* ========================================================================== */
/* CONFIG                                                                     */
/* ========================================================================== */

const API = "/api";


/* ========================================================================== */
/* GLOBAL STATE                                                               */
/* ========================================================================== */

const state = {

  currentItems: [],

  activeSchedule: null,

  lastStatus: null,

  currentUser: null,

  resetTargetUserId: null,

  idCounter: 1,

};


/* ========================================================================== */
/* DOM HELPERS                                                                */
/* ========================================================================== */

function $(selector) {

  return document.querySelector(selector);

}


function $all(selector) {

  return Array.from(
    document.querySelectorAll(selector)
  );

}


/* ========================================================================== */
/* GENERAL UTILITIES                                                          */
/* ========================================================================== */

function fmtBytes(bytes) {

  if (bytes < 1024) {

    return `${bytes} B`;

  }

  if (bytes < 1024 * 1024) {

    return `${(bytes / 1024).toFixed(1)} KB`;

  }

  return `${(
    bytes /
    (1024 * 1024)
  ).toFixed(2)} MB`;

}


function fmtTimestamp(iso) {

  if (!iso) {

    return "—";

  }

  try {

    const d =
      new Date(iso);

    return d.toLocaleString(
      undefined,
      {
        day: "2-digit",
        month: "short",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      }
    );

  } catch (error) {

    return iso;

  }

}


function escapeHtml(value) {

  const div =
    document.createElement("div");

  div.textContent =
    value == null
      ? ""
      : String(value);

  return div.innerHTML;

}


/* ========================================================================== */
/* TOAST                                                                      */
/* ========================================================================== */

function toast(
  message,
  type = "info"
) {

  const stack =
    $("#toastStack");

  if (!stack) {

    console.log(message);

    return;

  }

  const el =
    document.createElement("div");

  el.className =
    `toast ${
      type === "error"
        ? "toast-error"
        : type === "success"
        ? "toast-success"
        : ""
    }`;

  el.textContent =
    message;

  stack.appendChild(el);

  setTimeout(
    () => {

      el.remove();

    },
    4200
  );

}


/* ========================================================================== */
/* ALERTS                                                                     */
/* ========================================================================== */

function showAlert(
  selector,
  message
) {

  const el =
    $(selector);

  if (!el) {

    return;

  }

  el.textContent =
    message;

  el.hidden =
    false;

}


function hideAlert(selector) {

  const el =
    $(selector);

  if (!el) {

    return;

  }

  el.hidden =
    true;

}


/* ========================================================================== */
/* API CALL                                                                   */
/* ========================================================================== */

async function apiCall(
  path,
  options = {}
) {

  try {

    const headers = {

      ...(options.body instanceof FormData
        ? {}
        : {
            "Content-Type":
              "application/json"
          }),

      ...(options.headers || {}),

    };


    const response =
      await fetch(
        `${API}${path}`,
        {
          credentials: "same-origin",
          ...options,
          headers
        }
      );


    if (response.status === 401 && !path.startsWith("/auth/")) {
      window.location.replace("/login");
      throw new Error("Session expired. Please sign in.");
    }


    let body;


    try {

      body =
        await response.json();

    } catch (error) {

      body = {

        success: false,

        message:
          "Invalid server response."

      };

    }


    if (!response.ok) {

      const error =
        new Error(
          body.message ||
          `Request failed (${response.status})`
        );

      error.body =
        body;

      throw error;

    }


    return body;

  } catch (error) {

    if (
      error instanceof TypeError
    ) {

      throw new Error(
        "Cannot connect to backend. Make sure Flask is running at http://127.0.0.1:5000"
      );

    }

    throw error;

  }

}


/* ========================================================================== */
/* TIME FUNCTIONS                                                             */
/* ========================================================================== */

/*
   Convert 12-hour or 24-hour input into 24-hour HH:MM.

   Examples:

   01:00 PM -> 13:00
   01:45 PM -> 13:45
   12:00 AM -> 00:00
   12:00 PM -> 12:00
   13:00    -> 13:00
*/


function normalizeTime(value) {

  if (
    value === null ||
    value === undefined
  ) {

    return null;

  }


  let text =
    String(value)
      .trim()
      .toUpperCase();


  text =
    text.replace(
      /\s+/g,
      " "
    );


  /* -------------------------------------------------------- */
  /* 12 HOUR                                                  */
  /* -------------------------------------------------------- */

  let match =
    text.match(
      /^(\d{1,2}):(\d{2})\s*(AM|PM)$/
    );


  if (match) {

    let hour =
      Number(match[1]);

    const minute =
      Number(match[2]);

    const period =
      match[3];


    if (
      hour < 1 ||
      hour > 12 ||
      minute < 0 ||
      minute > 59
    ) {

      return null;

    }


    if (
      period === "AM"
    ) {

      if (hour === 12) {

        hour = 0;

      }

    } else {

      if (hour !== 12) {

        hour += 12;

      }

    }


    return (
      `${String(hour).padStart(2, "0")}:` +
      `${String(minute).padStart(2, "0")}`
    );

  }


  /* -------------------------------------------------------- */
  /* 24 HOUR                                                  */
  /* -------------------------------------------------------- */

  match =
    text.match(
      /^(\d{1,2}):(\d{2})$/
    );


  if (match) {

    const hour =
      Number(match[1]);

    const minute =
      Number(match[2]);


    if (
      hour < 0 ||
      hour > 23 ||
      minute < 0 ||
      minute > 59
    ) {

      return null;

    }


    return (
      `${String(hour).padStart(2, "0")}:` +
      `${String(minute).padStart(2, "0")}`
    );

  }


  return null;

}


/*
   Convert 24-hour HH:MM into 12-hour AM/PM.

   13:00 -> 01:00 PM
   13:45 -> 01:45 PM
   00:00 -> 12:00 AM
*/


function formatTime12(value) {

  if (
    value === null ||
    value === undefined ||
    value === ""
  ) {

    return "";

  }


  const text =
    String(value)
      .trim()
      .toUpperCase();


  /*
     Already AM/PM
  */

  if (
    /\b(AM|PM)\b/.test(text)
  ) {

    const normalized =
      normalizeTime(text);

    if (normalized) {

      return formatTime12(
        normalized
      );

    }

    return text;

  }


  const normalized =
    normalizeTime(text);


  if (!normalized) {

    return text;

  }


  const parts =
    normalized.split(":");


  let hour =
    Number(parts[0]);

  const minute =
    Number(parts[1]);


  const period =
    hour >= 12
      ? "PM"
      : "AM";


  if (hour === 0) {

    hour = 12;

  } else if (hour > 12) {

    hour -= 12;

  }


  return (
    `${String(hour).padStart(2, "0")}:` +
    `${String(minute).padStart(2, "0")} ` +
    period
  );

}


/*
   Convert time to total minutes.

   01:45 PM -> 825
*/


function timeToMinutes(value) {

  const normalized =
    normalizeTime(value);


  if (!normalized) {

    return null;

  }


  const parts =
    normalized.split(":");


  return (
    Number(parts[0]) * 60 +
    Number(parts[1])
  );

}


/* ========================================================================== */
/* NAVIGATION                                                                 */
/* ========================================================================== */

function setView(name) {

  $all(".view").forEach(
    view => {

      view.classList.remove(
        "active"
      );

    }
  );


  const target =
    $(`#view-${name}`);


  if (target) {

    target.classList.add(
      "active"
    );

  }


  $all(".nav-link").forEach(
    button => {

      button.classList.toggle(
        "active",
        button.dataset.view === name
      );

    }
  );


  const mainNav =
    $("#mainNav");


  if (mainNav) {

    mainNav.classList.remove(
      "open"
    );

  }


  if (
    name === "logs"
  ) {

    loadLogs();

  }


  if (
    name === "bellsystem"
  ) {

    loadHistory();

    refreshStatus();

  }


  if (
    name === "users" &&
    state.currentUser?.role === "manager"
  ) {

    loadUsers();

  }


  if (
    name === "settings" &&
    state.currentUser?.role === "manager"
  ) {

    loadSettings();

  }

}


$all(".nav-link").forEach(
  button => {

    button.addEventListener(
      "click",
      () => {

        setView(
          button.dataset.view
        );

      }
    );

  }
);


$all("[data-goto]").forEach(
  button => {

    button.addEventListener(
      "click",
      () => {

        setView(
          button.dataset.goto
        );

      }
    );

  }
);


if ($("#navToggle")) {

  $("#navToggle")
    .addEventListener(
      "click",
      () => {

        $("#mainNav")
          .classList.toggle(
            "open"
          );

      }
    );

}


/* ========================================================================== */
/* LIVE CLOCK                                                                 */
/* ========================================================================== */

function tickClock() {

  const now =
    new Date();


  const time =
    now.toLocaleTimeString(
      undefined,
      {
        hour12: true
      }
    );


  const date =
    now.toLocaleDateString(
      undefined,
      {
        weekday: "long",
        day: "2-digit",
        month: "long",
        year: "numeric"
      }
    );


  if ($("#clockTime")) {

    $("#clockTime").textContent =
      time;

  }


  if ($("#clockDate")) {

    $("#clockDate").textContent =
      date;

  }


  updateNextBell(
    now
  );

}


setInterval(
  tickClock,
  1000
);


tickClock();


/* ========================================================================== */
/* NEXT BELL — END TIME ONLY                                                  */
/* ========================================================================== */

/*
   THIS IS THE IMPORTANT PART.

   Start:
   01:00 PM

   End:
   01:45 PM

   NEXT BELL:
   01:45 PM

   Countdown:
   Until 01:45 PM

   START TIME IS NEVER USED FOR NEXT BELL.
*/


function updateNextBell(now) {

  const items =
    state.activeSchedule &&
    Array.isArray(
      state.activeSchedule.items
    )
      ? state.activeSchedule.items
      : [];


  const nextBellTime =
    $("#nextBellTime");

  const nextBellLabel =
    $("#nextBellLabel");

  const nextBellCountdown =
    $("#nextBellCountdown");


  if (
    !nextBellTime ||
    !nextBellLabel ||
    !nextBellCountdown
  ) {

    return;

  }


  if (!items.length) {

    nextBellTime.textContent =
      "—";

    nextBellLabel.textContent =
      "No schedule loaded";

    nextBellCountdown.textContent =
      "";

    return;

  }


  const currentHour =
    now.getHours();

  const currentMinute =
    now.getMinutes();

  const currentSecond =
    now.getSeconds();


  const currentSeconds =
    currentHour * 3600 +
    currentMinute * 60 +
    currentSecond;


  let nextItem =
    null;

  let nextEndSeconds =
    null;


  for (
    const item of items
  ) {

    if (
      !item ||
      !item.end
    ) {

      continue;

    }


    /*
       ONLY END TIME
    */

    const endMinutes =
      timeToMinutes(
        item.end
      );


    if (
      endMinutes === null
    ) {

      continue;

    }


    const endSeconds =
      endMinutes * 60;


    /*
       We only want future END times.
    */

    if (
      endSeconds > currentSeconds
    ) {

      if (
        nextEndSeconds === null ||
        endSeconds < nextEndSeconds
      ) {

        nextEndSeconds =
          endSeconds;

        nextItem =
          item;

      }

    }

  }


  /* -------------------------------------------------------- */
  /* NO MORE BELLS TODAY                                      */
  /* -------------------------------------------------------- */

  if (!nextItem) {

    nextBellTime.textContent =
      "—";

    nextBellLabel.textContent =
      "No further bells scheduled today";

    nextBellCountdown.textContent =
      "";

    return;

  }


  /* -------------------------------------------------------- */
  /* COUNTDOWN                                                */
  /* -------------------------------------------------------- */

  const difference =
    nextEndSeconds -
    currentSeconds;


  if (
    difference <= 0
  ) {

    nextBellTime.textContent =
      "—";

    nextBellLabel.textContent =
      "No further bells scheduled today";

    nextBellCountdown.textContent =
      "";

    return;

  }


  const hours =
    Math.floor(
      difference / 3600
    );


  const minutes =
    Math.floor(
      (difference % 3600) /
      60
    );


  const seconds =
    difference % 60;


  let countdown;


  if (
    hours > 0
  ) {

    countdown =
      `in ${hours} hr ` +
      `${String(minutes).padStart(2, "0")} min ` +
      `${String(seconds).padStart(2, "0")} sec`;

  } else {

    countdown =
      `in ${String(minutes).padStart(2, "0")} min ` +
      `${String(seconds).padStart(2, "0")} sec`;

  }


  /* -------------------------------------------------------- */
  /* DISPLAY END TIME                                         */
  /* -------------------------------------------------------- */

  nextBellTime.textContent =
    formatTime12(
      nextItem.end
    );


  nextBellLabel.textContent =
    `Period ${nextItem.period} — ${nextItem.label}`;


  nextBellCountdown.textContent =
    countdown;

}


/* ========================================================================== */
/* STATUS                                                                     */
/* ========================================================================== */

function setPill(
  element,
  kind,
  text
) {

  if (!element) {

    return;

  }


  element.className =
    `pill ${
      kind === "good"
        ? "pill-good"
        : kind === "bad"
        ? "pill-bad"
        : kind === "warn"
        ? "pill-warn"
        : ""
    }`;


  element.innerHTML =
    `<i class="dot"></i> ${escapeHtml(text)}`;

}


async function refreshStatus() {

  try {

    const res =
      await apiCall(
        "/status"
      );


    const data =
      res.data;


    state.lastStatus =
      data;


    const espConnected =
      data.esp32 &&
      data.esp32.connected;


    const connMode =
      data.connection_mode ||
      data.esp32?.mode ||
      "cloud";


    const espKind =
      espConnected
        ? "good"
        : connMode === "cloud"
        ? "warn"
        : "bad";


    const espText =
      espConnected
        ? "Connected"
        : connMode === "cloud"
        ? "Waiting"
        : "Offline";


    setPill(
      $("#statusEsp"),
      espKind,
      espText
    );


    setPill(
      $("#topEspPill"),
      espKind,
      `ESP8266 ${espText}`
    );


    setPill(
      $("#bsEspPill"),
      espKind,
      espText
    );


    if ($("#bsMode")) {

      $("#bsMode").textContent =
        connMode === "cloud"
          ? "Cloud Polling (HTTPS)"
          : "Direct LAN (HTTP)";

    }


    if ($("#bsIp")) {

      $("#bsIp").textContent =
        data.esp32?.ip || "—";

    }


    if ($("#bsFirmware")) {

      $("#bsFirmware").textContent =
        data.esp32?.firmware || "—";

    }


    if ($("#bsDeviceTime")) {

      $("#bsDeviceTime").textContent =
        data.esp32?.device_time ||
        (data.esp32?.time_valid ? "Synced" : "—");

    }


    if ($("#bsEspSchedules")) {

      const sc = data.esp32?.schedule_count;
      const sv = data.esp32?.schedule_version;
      $("#bsEspSchedules").textContent =
        typeof sc === "number"
          ? `${sc} rows${sv ? ` (v${sv})` : ""}`
          : "—";

    }


    if ($("#bsHandshake")) {

      $("#bsHandshake").textContent =
        fmtTimestamp(
          data.esp32?.last_handshake
        );

    }


    if ($("#mockChip")) {

      $("#mockChip").hidden =
        !data.mock_mode;

    }


    if (
      data.schedule &&
      data.schedule.loaded
    ) {

      const sStatus = data.schedule.status;

      setPill(
        $("#statusSchedule"),
        sStatus === "pending_sync" ? "warn" : "good",
        sStatus === "pending_sync" ? "Pending Sync" : "Loaded"
      );

    } else {

      setPill(
        $("#statusSchedule"),
        "warn",
        "Not Loaded"
      );

    }


    if ($("#scheduleVersion")) {

      $("#scheduleVersion").textContent =
        data.schedule?.version
          ? `v${data.schedule.version}`
          : "—";

    }


    if ($("#lastSync")) {

      $("#lastSync").textContent =
        fmtTimestamp(
          data.schedule?.dispatched_at ||
          data.esp32?.last_sync
        );

    }


    if ($("#sendToEsp32Btn")) {

      const hasSchedule =
        state.currentItems.length > 0;


      $("#sendToEsp32Btn").disabled =
        !(
          hasSchedule &&
          (espConnected || connMode === "cloud")
        );

    }


    if ($("#testBellBtn")) {

      $("#testBellBtn").disabled =
        !(espConnected || connMode === "cloud");

    }


    if ($("#statusBackend")) {

      setPill(
        $("#statusBackend"),
        "good",
        "Online"
      );

    }


  } catch (error) {

    console.error(
      error
    );


    setPill(
      $("#statusEsp"),
      "bad",
      "Unknown"
    );


    setPill(
      $("#topEspPill"),
      "bad",
      "ESP32 Unknown"
    );


    setPill(
      $("#statusBackend"),
      "bad",
      "Offline"
    );

  }

}


setInterval(
  refreshStatus,
  8000
);


/* ========================================================================== */
/* LOAD ACTIVE SCHEDULE                                                       */
/* ========================================================================== */

async function loadActiveSchedule() {

  try {

    const res =
      await apiCall(
        "/schedule"
      );


    const schedule =
      res.data.schedule;


    state.activeSchedule =
      schedule;


    if (
      schedule &&
      Array.isArray(
        schedule.items
      ) &&
      schedule.items.length
    ) {

      state.currentItems =
        schedule.items.map(
          cloneItem
        );


      renderTable();


      updateValidationBadge(
        null
      );

    }


    renderDashboardSummary();


  } catch (error) {

    console.error(
      error
    );

  }

}


/* ========================================================================== */
/* CLONE ITEM                                                                 */
/* ========================================================================== */

function cloneItem(item) {

  return {

    period:
      item.period,

    start:
      item.start,

    end:
      item.end,

    label:
      item.label,

    tone:
      item.tone ||
      "Short Ring",

    _localId:
      state.idCounter++

  };

}


/* ========================================================================== */
/* DASHBOARD SUMMARY                                                          */
/* ========================================================================== */

function renderDashboardSummary() {

  const container =
    $("#dashScheduleSummary");


  if (!container) {

    return;

  }


  const items =
    state.activeSchedule &&
    Array.isArray(
      state.activeSchedule.items
    )
      ? state.activeSchedule.items
      : [];


  if (!items.length) {

    container.innerHTML =
      `
      <p class="empty-note">
        No schedule saved yet.
        Upload a timetable PDF to begin.
      </p>
      `;

    return;

  }


  container.innerHTML =
    items
      .slice(0, 8)
      .map(
        item => {

          return `
            <div class="summary-row">

              <span>
                P${escapeHtml(item.period)}
                · ${escapeHtml(
                  formatTime12(item.start)
                )}
                –
                ${escapeHtml(
                  formatTime12(item.end)
                )}
                · ${escapeHtml(item.label)}
              </span>

              <span class="tone-tag tone-${toneClass(item.tone)}">
                ${escapeHtml(item.tone)}
              </span>

            </div>
          `;

        }
      )
      .join("");

}


/* ========================================================================== */
/* TONE                                                                       */
/* ========================================================================== */

function toneClass(tone) {

  if (
    tone === "Long Ring"
  ) {

    return "Long";

  }


  if (
    tone === "Double Ring"
  ) {

    return "Double";

  }


  return "Short";

}


/* ========================================================================== */
/* PDF UPLOAD                                                                 */
/* ========================================================================== */

let selectedFile =
  null;


const MAX_SIZE =
  15 * 1024 * 1024;


const dropzone =
  $("#dropzone");


const fileInput =
  $("#fileInput");


if (
  dropzone &&
  fileInput
) {

  dropzone.addEventListener(
    "click",
    event => {

      if (
        event.target.id !==
        "browseBtn"
      ) {

        fileInput.click();

      }

    }
  );

}


if ($("#browseBtn")) {

  $("#browseBtn")
    .addEventListener(
      "click",
      event => {

        event.stopPropagation();

        fileInput.click();

      }
    );

}


[
  "dragenter",
  "dragover"
].forEach(
  eventName => {

    if (!dropzone) {

      return;

    }


    dropzone.addEventListener(
      eventName,
      event => {

        event.preventDefault();

        dropzone.classList.add(
          "dragover"
        );

      }
    );

  }
);


[
  "dragleave",
  "drop"
].forEach(
  eventName => {

    if (!dropzone) {

      return;

    }


    dropzone.addEventListener(
      eventName,
      event => {

        event.preventDefault();

        dropzone.classList.remove(
          "dragover"
        );

      }
    );

  }
);


if (dropzone) {

  dropzone.addEventListener(
    "drop",
    event => {

      const file =
        event.dataTransfer.files[0];


      if (file) {

        handleFileSelect(
          file
        );

      }

    }
  );

}


if (fileInput) {

  fileInput.addEventListener(
    "change",
    () => {

      if (
        fileInput.files[0]
      ) {

        handleFileSelect(
          fileInput.files[0]
        );

      }

    }
  );

}


/* ========================================================================== */
/* FILE SELECT                                                                */
/* ========================================================================== */

function handleFileSelect(
  file
) {

  hideAlert(
    "#uploadError"
  );


  hideAlert(
    "#uploadWarning"
  );


  if (
    !file.name
      .toLowerCase()
      .endsWith(".pdf")
  ) {

    showAlert(
      "#uploadError",
      "Only PDF files are supported."
    );

    return;

  }


  if (
    file.size >
    MAX_SIZE
  ) {

    showAlert(
      "#uploadError",
      `File is ${fmtBytes(file.size)} — maximum allowed size is 15 MB.`
    );

    return;

  }


  selectedFile =
    file;


  if ($("#fileChipName")) {

    $("#fileChipName").textContent =
      file.name;

  }


  if ($("#fileChipSize")) {

    $("#fileChipSize").textContent =
      fmtBytes(file.size);

  }


  if ($("#fileChip")) {

    $("#fileChip").hidden =
      false;

  }


  if ($("#uploadBtn")) {

    $("#uploadBtn").disabled =
      false;

  }

}


/* ========================================================================== */
/* REMOVE FILE                                                                */
/* ========================================================================== */

if ($("#fileRemoveBtn")) {

  $("#fileRemoveBtn")
    .addEventListener(
      "click",
      () => {

        selectedFile =
          null;


        if (fileInput) {

          fileInput.value =
            "";

        }


        if ($("#fileChip")) {

          $("#fileChip").hidden =
            true;

        }


        if ($("#uploadBtn")) {

          $("#uploadBtn").disabled =
            true;

        }

      }
    );

}


/* ========================================================================== */
/* UPLOAD BUTTON                                                              */
/* ========================================================================== */

if ($("#uploadBtn")) {

  $("#uploadBtn")
    .addEventListener(
      "click",
      () => {

        if (!selectedFile) {

          return;

        }


        uploadFile(
          selectedFile
        );

      }
    );

}


/* ========================================================================== */
/* UPLOAD FILE                                                                */
/* ========================================================================== */

function uploadFile(file) {

  hideAlert(
    "#uploadError"
  );


  hideAlert(
    "#uploadWarning"
  );


  const formData =
    new FormData();


  formData.append(
    "file",
    file
  );


  const progressWrap =
    $("#uploadProgress");


  const progressBar =
    $("#uploadProgressBar");


  if (progressWrap) {

    progressWrap.hidden =
      false;

  }


  if (progressBar) {

    progressBar.style.width =
      "0%";

  }


  if ($("#uploadBtn")) {

    $("#uploadBtn").disabled =
      true;

  }


  const xhr =
    new XMLHttpRequest();


  xhr.open(
    "POST",
    `${API}/upload`
  );


  xhr.upload.addEventListener(
    "progress",
    event => {

      if (
        event.lengthComputable &&
        progressBar
      ) {

        const pct =
          Math.round(
            (
              event.loaded /
              event.total
            ) * 100
          );


        progressBar.style.width =
          `${pct}%`;

      }

    }
  );


  xhr.onload =
    () => {

      if (progressWrap) {

        progressWrap.hidden =
          true;

      }


      if ($("#uploadBtn")) {

        $("#uploadBtn").disabled =
          false;

      }


      let body;


      try {

        body =
          JSON.parse(
            xhr.responseText
          );

      } catch (error) {

        body =
          null;

      }


      if (
        xhr.status >= 200 &&
        xhr.status < 300 &&
        body &&
        body.success
      ) {

        const data =
          body.data;


        const items =
          data.items || [];


        /*
           Backend may return 24-hour.
           We keep backend data internally.
           UI converts it to 12-hour.
        */

        state.currentItems =
          items.map(
            cloneItem
          );


        renderTable();


        updateValidationBadge(
          null
        );


        toast(
          `Timetable extracted (${items.length} rows, ${data.strategy_used || "PDF"} strategy).`,
          "success"
        );


        if (
          data.warnings &&
          data.warnings.length
        ) {

          showAlert(
            "#uploadWarning",
            data.warnings.join(" ")
          );

        }


        refreshStatus();


      } else {

        const message =
          body?.message ||
          "Upload failed.";


        showAlert(
          "#uploadError",
          message
        );


        toast(
          message,
          "error"
        );

      }

    };


  xhr.onerror =
    () => {

      if (progressWrap) {

        progressWrap.hidden =
          true;

      }


      if ($("#uploadBtn")) {

        $("#uploadBtn").disabled =
          false;

      }


      showAlert(
        "#uploadError",
        "Network error while uploading. Check that Flask is running."
      );

    };


  xhr.send(
    formData
  );

}


/* ========================================================================== */
/* TIMETABLE                                                                   */
/* ========================================================================== */

const TONES = [

  "Short Ring",

  "Long Ring",

  

];


/* ========================================================================== */
/* RENDER TABLE                                                               */
/* ========================================================================== */

function renderTable() {

  const tbody =
    $("#scheduleTableBody");


  if (!tbody) {

    return;

  }


  if (
    !state.currentItems.length
  ) {

    tbody.innerHTML =
      `
      <tr class="empty-row">

        <td colspan="6">

          No timetable loaded yet.
          Upload a PDF or add a row manually.

        </td>

      </tr>
      `;


    if ($("#sendToEsp32Btn")) {

      $("#sendToEsp32Btn").disabled =
        true;

    }


    return;

  }


  tbody.innerHTML =
    state.currentItems
      .map(
        (item, index) => {

          return `
            <tr data-idx="${index}">

              <td>

                <input
                  class="cell-input period-input"
                  data-field="period"
                  value="${escapeHtml(
                    item.period
                  )}"
                >

              </td>


              <td>

                <input
                  class="cell-input time-input"
                  data-field="start"
                  value="${escapeHtml(
                    formatTime12(
                      item.start
                    )
                  )}"
                  placeholder="08:00 AM"
                  autocomplete="off"
                >

              </td>


              <td>

                <input
                  class="cell-input time-input"
                  data-field="end"
                  value="${escapeHtml(
                    formatTime12(
                      item.end
                    )
                  )}"
                  placeholder="08:45 AM"
                  autocomplete="off"
                >

              </td>


              <td>

                <input
                  class="cell-input"
                  data-field="label"
                  value="${escapeHtml(
                    item.label
                  )}"
                >

              </td>


              <td>

                <select
                  class="tone-select"
                  data-field="tone"
                >

                  ${TONES.map(
                    tone => `
                      <option
                        value="${escapeHtml(tone)}"
                        ${
                          tone ===
                          item.tone
                            ? "selected"
                            : ""
                        }
                      >
                        ${escapeHtml(tone)}
                      </option>
                    `
                  ).join("")}

                </select>

              </td>


              <td>

                <button
                  class="row-delete-btn"
                  data-action="delete"
                  type="button"
                >
                  Delete
                </button>

              </td>

            </tr>
          `;

        }
      )
      .join("");

}


/* ========================================================================== */
/* TABLE INPUT EVENTS                                                         */
/* ========================================================================== */

if (
  $("#scheduleTableBody")
) {

  $("#scheduleTableBody")
    .addEventListener(
      "input",
      event => {

        const row =
          event.target.closest(
            "tr"
          );


        if (!row) {

          return;

        }


        const index =
          Number(
            row.dataset.idx
          );


        const field =
          event.target.dataset.field;


        if (
          field &&
          state.currentItems[index]
        ) {

          state.currentItems[index][field] =
            event.target.value;

        }

      }
    );


  $("#scheduleTableBody")
    .addEventListener(
      "change",
      event => {

        const row =
          event.target.closest(
            "tr"
          );


        if (!row) {

          return;

        }


        const index =
          Number(
            row.dataset.idx
          );


        const field =
          event.target.dataset.field;


        if (
          field &&
          state.currentItems[index]
        ) {

          state.currentItems[index][field] =
            event.target.value;

        }

      }
    );


  $("#scheduleTableBody")
    .addEventListener(
      "click",
      event => {

        if (
          event.target.dataset.action !==
          "delete"
        ) {

          return;

        }


        const row =
          event.target.closest(
            "tr"
          );


        if (!row) {

          return;

        }


        const index =
          Number(
            row.dataset.idx
          );


        state.currentItems.splice(
          index,
          1
        );


        renderTable();


        renderDashboardSummary();

      }
    );

}


/* ========================================================================== */
/* ADD ROW                                                                    */
/* ========================================================================== */

if ($("#addRowBtn")) {

  $("#addRowBtn")
    .addEventListener(
      "click",
      () => {

        state.currentItems.push({

          period:
            String(
              state.currentItems.length + 1
            ),

          /*
             DEFAULT UI TIME = 12 HOUR
          */

          start:
            "08:00 AM",

          end:
            "08:45 AM",

          label:
            "New Period",

          tone:
            "Short Ring",

          _localId:
            state.idCounter++

        });


        renderTable();

      }
    );

}


/* ========================================================================== */
/* RESET                                                                      */
/* ========================================================================== */

if ($("#resetBtn")) {

  $("#resetBtn")
    .addEventListener(
      "click",
      () => {

        if (
          state.activeSchedule &&
          Array.isArray(
            state.activeSchedule.items
          )
        ) {

          state.currentItems =
            state.activeSchedule.items.map(
              cloneItem
            );

        } else {

          state.currentItems =
            [];

        }


        renderTable();


        updateValidationBadge(
          null
        );

      }
    );

}


/* ========================================================================== */
/* VALIDATION                                                                 */
/* ========================================================================== */

function updateValidationBadge(
  errors
) {

  const badge =
    $("#validationBadge");


  const errorBox =
    $("#validationErrors");


  if (
    !badge ||
    !errorBox
  ) {

    return;

  }


  if (
    errors === null
  ) {

    badge.className =
      "validation-badge";


    badge.textContent =
      "Not yet validated";


    errorBox.hidden =
      true;


    return;

  }


  if (
    errors.length === 0
  ) {

    badge.className =
      "validation-badge ok";


    badge.textContent =
      "✓ Schedule valid";


    errorBox.hidden =
      true;


    return;

  }


  badge.className =
    "validation-badge bad";


  badge.textContent =
    `⚠ Schedule contains ${errors.length} error${
      errors.length > 1
        ? "s"
        : ""
    }`;


  errorBox.hidden =
    false;


  errorBox.innerHTML =
    `
      <strong>
        Problem rows:
      </strong>

      <ul>

        ${errors
          .map(
            error =>
              `
              <li>
                ${escapeHtml(
                  error.message
                )}
              </li>
              `
          )
          .join("")}

      </ul>
    `;

}


if ($("#validationBadge")) {

  $("#validationBadge")
    .addEventListener(
      "click",
      () => {

        if (
          $("#validationBadge")
            .classList
            .contains("bad")
        ) {

          $("#validationErrors")
            .hidden =
            !$("#validationErrors")
              .hidden;

        }

      }
    );

}


/* ========================================================================== */
/* STRIP LOCAL IDS + NORMALIZE TIMES                                          */
/* ========================================================================== */

function stripLocalIds(
  items
) {

  return items.map(
    item => {

      return {

        period:
          item.period,

        /*
           SEND 24-HOUR TO BACKEND
        */

        start:
          normalizeTime(
            item.start
          ),

        end:
          normalizeTime(
            item.end
          ),

        label:
          item.label,

        tone:
          item.tone ||
          "Short Ring"

      };

    }
  );

}


/* ========================================================================== */
/* VALIDATE BUTTON                                                            */
/* ========================================================================== */

if ($("#validateBtn")) {

  $("#validateBtn")
    .addEventListener(
      "click",
      async () => {

        try {

          const res =
            await apiCall(
              "/schedule/validate",
              {

                method:
                  "POST",

                body:
                  JSON.stringify({
                    items:
                      stripLocalIds(
                        state.currentItems
                      )
                  })

              }
            );


          updateValidationBadge(
            res.data.errors
          );


          if (
            res.data.valid
          ) {

            toast(
              "Schedule is valid.",
              "success"
            );

          }

        } catch (error) {

          toast(
            error.message,
            "error"
          );

        }

      }
    );

}


/* ========================================================================== */
/* SAVE SCHEDULE                                                              */
/* ========================================================================== */

if ($("#saveScheduleBtn")) {

  $("#saveScheduleBtn")
    .addEventListener(
      "click",
      async () => {

        try {

          const items =
            stripLocalIds(
              state.currentItems
            );


          const res =
            await apiCall(
              "/schedule",
              {

                method:
                  "POST",

                body:
                  JSON.stringify({

                    items:

                      items,

                    filename:

                      state.activeSchedule
                        ? state.activeSchedule
                            .source_filename
                        : null

                  })

              }
            );


          state.activeSchedule =
            res.data.schedule;


          state.currentItems =
            res.data.schedule.items.map(
              cloneItem
            );


          renderTable();


          updateValidationBadge(
            []
          );


          renderDashboardSummary();


          toast(
            `Schedule saved as version ${res.data.schedule.version}.`,
            "success"
          );


          refreshStatus();

        } catch (error) {

          if (
            error.body &&
            error.body.data &&
            error.body.data.errors
          ) {

            updateValidationBadge(
              error.body.data.errors
            );

          }


          toast(
            error.message,
            "error"
          );

        }

      }
    );

}


/* ========================================================================== */
/* SEND TO ESP32                                                              */
/* ========================================================================== */

if ($("#sendToEsp32Btn")) {

  $("#sendToEsp32Btn")
    .addEventListener(
      "click",
      async () => {

        const button =
          $("#sendToEsp32Btn");


        button.disabled =
          true;


        button.textContent =
          "SENDING…";


        hideAlert(
          "#dispatchResult"
        );


        try {

          const items =
            stripLocalIds(
              state.currentItems
            );


          const res =
            await apiCall(
              "/send-to-esp32",
              {

                method:
                  "POST",

                body:
                  JSON.stringify({

                    items:
                      items,

                    filename:
                      state.activeSchedule
                        ? state.activeSchedule
                            .source_filename
                        : null

                  })

              }
            );


          state.activeSchedule =
            res.data.schedule;


          state.currentItems =
            res.data.schedule.items.map(
              cloneItem
            );


          renderTable();


          renderDashboardSummary();


          const result =
            $("#dispatchResult");


          if (result) {

            result.className =
              "alert alert-success";


            result.textContent =
              res.message;


            result.hidden =
              false;

          }


          toast(
            "Schedule dispatched to ESP32.",
            "success"
          );


          refreshStatus();

        } catch (error) {

          const result =
            $("#dispatchResult");


          let message =
            error.message;


          if (
            error.body &&
            error.body.data &&
            error.body.data.errors
          ) {

            message +=
              " — " +
              error.body.data.errors
                .map(
                  item =>
                    item.message
                )
                .join(" ");

          }


          if (result) {

            result.className =
              "alert alert-error";


            result.textContent =
              message;


            result.hidden =
              false;

          }


          toast(
            message,
            "error"
          );

        } finally {

          button.disabled =
            false;


          button.textContent =
            "SEND TO BELL SYSTEM";


          refreshStatus();

        }

      }
    );

}


/* ========================================================================== */
/* CONFIRMATION MODAL                                                         */
/* ========================================================================== */

function openConfirm(
  title,
  body,
  action
) {

  const modal =
    $("#confirmModal");


  const titleElement =
    $("#confirmModalTitle");


  const bodyElement =
    $("#confirmModalBody");


  if (!modal) {

    console.error(
      "confirmModal element not found."
    );

    return;

  }


  if (titleElement) {

    titleElement.textContent =
      title;

  }


  if (bodyElement) {

    bodyElement.textContent =
      body;

  }


  modal.hidden =
    false;


  modal.style.display =
    "flex";


  modal.classList.add(
    "modal-visible"
  );


  window.chronoForgeConfirmAction =
    action;

}


function closeConfirm() {

  const modal =
    $("#confirmModal");


  if (!modal) {

    return;

  }


  modal.hidden =
    true;


  modal.style.display =
    "none";


  modal.classList.remove(
    "modal-visible"
  );


  window.chronoForgeConfirmAction =
    null;

}


/* ========================================================================== */
/* CANCEL CONFIRMATION                                                        */
/* ========================================================================== */

if (
  $("#confirmModalCancel")
) {

  $("#confirmModalCancel")
    .addEventListener(
      "click",
      event => {

        event.preventDefault();

        event.stopPropagation();


        closeConfirm();


        toast(
          "Bell test cancelled.",
          "info"
        );

      }
    );

}


/* ========================================================================== */
/* CONFIRM                                                                     */
/* ========================================================================== */

if (
  $("#confirmModalConfirm")
) {

  $("#confirmModalConfirm")
    .addEventListener(
      "click",
      async event => {

        event.preventDefault();

        event.stopPropagation();


        const action =
          window.chronoForgeConfirmAction;


        closeConfirm();


        if (
          typeof action ===
          "function"
        ) {

          await action();

        }

      }
    );

}


/* ========================================================================== */
/* OUTSIDE MODAL                                                              */
/* ========================================================================== */

if ($("#confirmModal")) {

  $("#confirmModal")
    .addEventListener(
      "click",
      event => {

        if (
          event.target ===
          $("#confirmModal")
        ) {

          closeConfirm();


          toast(
            "Bell test cancelled.",
            "info"
          );

        }

      }
    );

}


/* ========================================================================== */
/* ESC                                                                         */
/* ========================================================================== */

document.addEventListener(
  "keydown",
  event => {

    if (
      event.key ===
        "Escape" &&
      $("#confirmModal") &&
      !$("#confirmModal").hidden
    ) {

      closeConfirm();


      toast(
        "Bell test cancelled.",
        "info"
      );

    }

  }
);


/* ========================================================================== */
/* TEST BELL                                                                  */
/* ========================================================================== */

if ($("#testBellBtn")) {

  $("#testBellBtn")
    .addEventListener(
      "click",
      event => {

        event.preventDefault();

        event.stopPropagation();


        openConfirm(

          "Test the bell?",

          "This will briefly activate the relay through the ESP32 for a manual test.",

          triggerBellTest

        );

      }
    );

}


/* ========================================================================== */
/* ACTUAL BELL TEST                                                           */
/* ========================================================================== */

async function triggerBellTest() {

  hideAlert(
    "#testBellResult"
  );


  const button =
    $("#testBellBtn");


  if (!button) {

    return;

  }


  button.disabled =
    true;


  button.textContent =
    "TESTING…";


  try {

    const res =
      await apiCall(
        "/bell/test",
        {

          method:
            "POST"

        }
      );


    const message =
      res.message ||
      "Bell test completed.";


    const result =
      $("#testBellResult");


    if (result) {

      result.className =
        "alert alert-success";


      result.textContent =
        message;


      result.hidden =
        false;

    }


    toast(
      message,
      "success"
    );

  } catch (error) {

    const result =
      $("#testBellResult");


    if (result) {

      result.className =
        "alert alert-error";


      result.textContent =
        error.message ||
        "Bell test failed.";


      result.hidden =
        false;

    }


    toast(
      error.message ||
      "Bell test failed.",
      "error"
    );

  } finally {

    button.disabled =
      false;


    button.textContent =
      "Test Bell (5s)";


    refreshStatus();

  }

}


/* ========================================================================== */
/* HISTORY                                                                    */
/* ========================================================================== */

async function loadHistory() {

  try {

    const res =
      await apiCall(
        "/schedules"
      );


    const rows =
      res.data.schedules;


    const tbody =
      $("#historyTableBody");


    if (!tbody) {

      return;

    }


    if (
      !rows.length
    ) {

      tbody.innerHTML =
        `
        <tr class="empty-row">

          <td colspan="5">
            No schedule history yet.
          </td>

        </tr>
        `;

      return;

    }


    tbody.innerHTML =
      rows
        .map(
          schedule => {

            return `
              <tr>

                <td>
                  v${escapeHtml(
                    schedule.version
                  )}
                </td>

                <td>
                  ${escapeHtml(
                    schedule.source_filename ||
                    "—"
                  )}
                </td>

                <td>
                  ${fmtTimestamp(
                    schedule.created_at
                  )}
                </td>

                <td>
                  ${fmtTimestamp(
                    schedule.dispatched_at
                  )}
                </td>

                <td>

                  <span class="tone-tag ${
                    schedule.status ===
                    "active"
                      ? "tone-Double"
                      : ""
                  }">

                    ${escapeHtml(
                      schedule.status
                    )}

                  </span>

                </td>

              </tr>
            `;

          }
        )
        .join("");

  } catch (error) {

    toast(
      "Could not load schedule history.",
      "error"
    );

  }

}


/* ========================================================================== */
/* LOGS                                                                       */
/* ========================================================================== */

if ($("#refreshLogsBtn")) {

  $("#refreshLogsBtn")
    .addEventListener(
      "click",
      loadLogs
    );

}


async function loadLogs() {

  try {

    const res =
      await apiCall(
        "/logs?limit=150"
      );


    const logs =
      res.data.logs;


    const list =
      $("#logList");


    if (!list) {

      return;

    }


    if (
      !logs.length
    ) {

      list.innerHTML =
        `
        <li class="empty-note">
          No activity yet.
        </li>
        `;

      return;

    }


    list.innerHTML =
      logs
        .map(
          log => {

            return `
              <li class="log-item">

                <span class="log-time">
                  ${fmtTimestamp(
                    log.timestamp
                  )}
                </span>

                <span class="log-level log-level-${escapeHtml(
                  log.level
                )}">
                  ${escapeHtml(
                    log.level
                  )}
                </span>

                <span>

                  <span class="log-event">
                    ${escapeHtml(
                      log.event
                    )}
                  </span>

                  ${
                    log.details
                      ? `
                        <span class="log-details">
                          ${escapeHtml(
                            log.details
                          )}
                        </span>
                      `
                      : ""
                  }

                </span>

              </li>
            `;

          }
        )
        .join("");

  } catch (error) {

    toast(
      "Could not load activity logs.",
      "error"
    );

  }

}


/* ========================================================================== */
/* SETTINGS                                                                   */
/* ========================================================================== */

function syncSettingsModeVisibility() {
  const mode = $("#cfgConnectionMode")?.value || "cloud";
  const cloudGroup = $("#cloudSettingsGroup");
  const lanGroup = $("#lanSettingsGroup");
  if (cloudGroup) cloudGroup.hidden = mode !== "cloud";
  if (lanGroup) lanGroup.hidden = mode !== "lan";
}


if ($("#cfgConnectionMode")) {
  $("#cfgConnectionMode").addEventListener(
    "change",
    syncSettingsModeVisibility
  );
}


if ($("#copyDeviceKeyBtn")) {
  $("#copyDeviceKeyBtn").addEventListener(
    "click",
    async () => {
      const val = $("#cfgDeviceApiKey")?.value || "";
      if (!val) return;
      try {
        await navigator.clipboard.writeText(val);
        toast("Device API key copied.", "success");
      } catch (e) {
        toast("Copy failed — select and copy manually.", "error");
      }
    }
  );
}


if ($("#regenDeviceKeyBtn")) {
  $("#regenDeviceKeyBtn").addEventListener(
    "click",
    async () => {
      try {
        await apiCall("/settings", {
          method: "POST",
          body: JSON.stringify({ regenerate_device_key: true })
        });
        await loadSettings();
        toast("New Device API key generated. Update your ESP8266 sketch.", "success");
      } catch (e) {
        toast(e.message || "Could not regenerate key.", "error");
      }
    }
  );
}


if ($("#clearEspScheduleBtn")) {
  $("#clearEspScheduleBtn").addEventListener(
    "click",
    async () => {
      if (!confirm("Clear the stored schedule on the ESP8266?")) return;
      try {
        const res = await apiCall("/schedule/clear", { method: "POST" });
        const result = $("#testBellResult");
        if (result) {
          result.className = "alert alert-success";
          result.textContent = res.message || "Schedule clear requested.";
          result.hidden = false;
        }
        toast(res.message || "Schedule clear requested.", "success");
      } catch (e) {
        toast(e.message || "Schedule clear failed.", "error");
      }
    }
  );
}


async function loadSettings() {

  try {

    const res =
      await apiCall(
        "/settings"
      );


    const config =
      res.data.settings;


    if ($("#cfgConnectionMode")) {

      const isCloudHost = Boolean(config.is_cloud_host);
      $("#cfgConnectionMode").value =
        isCloudHost ? "cloud" : (config.connection_mode || "cloud");
      $("#cfgConnectionMode").disabled = isCloudHost;

      const optLan = $("#optLanMode");
      if (optLan) optLan.disabled = isCloudHost;

      const notice = $("#cloudHostNotice");
      if (notice) notice.hidden = !isCloudHost;

    }


    if ($("#cfgDeviceApiKey")) {

      $("#cfgDeviceApiKey").value =
        config.device_api_key || "";

      $("#cfgDeviceApiKey").readOnly =
        Boolean(config.device_api_key_from_env);

    }


    if ($("#regenDeviceKeyBtn")) {

      $("#regenDeviceKeyBtn").disabled =
        Boolean(config.device_api_key_from_env);

    }


    if ($("#cfgDeviceKeyNote") && config.device_api_key_from_env) {

      $("#cfgDeviceKeyNote").textContent =
        "Managed by the DEVICE_API_KEY environment variable on Render. Update it in Render's Environment tab if you want to rotate it.";

    }


    if ($("#cfgOnlineWindow")) {

      $("#cfgOnlineWindow").value =
        config.device_online_window_seconds || 90;

    }


    if ($("#cfgHost")) {

      $("#cfgHost").value =
        config.esp32_host || "";

    }


    if ($("#cfgPort")) {

      $("#cfgPort").value =
        config.esp32_port || "";

    }


    if ($("#cfgTimeout")) {

      $("#cfgTimeout").value =
        config.esp32_timeout_seconds ||
        3;

    }


    if ($("#cfgBellDuration")) {

      $("#cfgBellDuration").value =
        config.bell_test_duration_seconds ||
        5;

    }


    if ($("#cfgMockMode")) {

      $("#cfgMockMode").checked =
        String(
          config.mock_mode
        ).toLowerCase() ===
        "true";

    }


    syncSettingsModeVisibility();

  } catch (error) {

    toast(
      "Could not load settings.",
      "error"
    );

  }

}


/* ========================================================================== */
/* SAVE SETTINGS                                                              */
/* ========================================================================== */

if ($("#settingsForm")) {

  $("#settingsForm")
    .addEventListener(
      "submit",
      async event => {

        event.preventDefault();


        try {

          const data = {

            connection_mode:
              $("#cfgConnectionMode")?.value ||
              "cloud",

            device_api_key:
              $("#cfgDeviceApiKey")?.value.trim() ||
              "",

            device_online_window_seconds:
              $("#cfgOnlineWindow")?.value ||
              "90",

            esp32_host:
              $("#cfgHost")?.value.trim() ||
              "",

            esp32_port:
              $("#cfgPort")?.value.trim() ||
              "80",

            esp32_timeout_seconds:
              $("#cfgTimeout")?.value ||
              "3",

            bell_test_duration_seconds:
              $("#cfgBellDuration")?.value ||
              "5",

            mock_mode:
              $("#cfgMockMode")?.checked ||
              false

          };


          await apiCall(
            "/settings",
            {

              method:
                "POST",

              body:
                JSON.stringify(data)

            }
          );


          if (
            $("#settingsResult")
          ) {

            $("#settingsResult")
              .className =
              "alert alert-success";


            $("#settingsResult")
              .textContent =
              "Settings saved.";


            $("#settingsResult")
              .hidden =
              false;

          }


          toast(
            "Settings saved.",
            "success"
          );


          refreshStatus();

        } catch (error) {

          if (
            $("#settingsResult")
          ) {

            $("#settingsResult")
              .className =
              "alert alert-error";


            $("#settingsResult")
              .textContent =
              error.message;


            $("#settingsResult")
              .hidden =
              false;

          }


          toast(
            error.message,
            "error"
          );

        }

      }
    );

}


/* ========================================================================== */
/* AUTH, ACCOUNT BAR & USER MANAGEMENT                                        */
/* ========================================================================== */

function applyUserUI(user) {
  state.currentUser = user;
  const isManager = user && user.role === "manager";

  const chip = $("#userChip");
  if (chip && user) {
    chip.hidden = false;
    if ($("#userChipName")) $("#userChipName").textContent = user.full_name || user.username;
    const roleEl = $("#userChipRole");
    if (roleEl) {
      roleEl.textContent = isManager ? "MANAGER" : "USER";
      roleEl.classList.toggle("role-manager", isManager);
    }
  }

  if ($("#navUsersBtn")) $("#navUsersBtn").hidden = !isManager;
  if ($("#navSettingsBtn")) $("#navSettingsBtn").hidden = !isManager;
  if ($("#clearEspScheduleBtn")) $("#clearEspScheduleBtn").hidden = !isManager;
}


async function loadCurrentUser() {
  const res = await apiCall("/auth/status");
  const data = res.data || {};
  if (!data.authenticated || !data.user) {
    window.location.replace("/login");
    return null;
  }
  applyUserUI(data.user);
  return data.user;
}


if ($("#logoutBtn")) {
  $("#logoutBtn").addEventListener("click", async () => {
    try {
      await apiCall("/auth/logout", { method: "POST" });
    } catch (e) {}
    window.location.replace("/login");
  });
}


if ($("#openChangePwBtn")) {
  $("#openChangePwBtn").addEventListener("click", () => {
    if ($("#curPwInput")) $("#curPwInput").value = "";
    if ($("#newPwInput")) $("#newPwInput").value = "";
    hideAlert("#changePwResult");
    if ($("#changePwModal")) $("#changePwModal").hidden = false;
  });
}


if ($("#changePwCancel")) {
  $("#changePwCancel").addEventListener("click", () => {
    if ($("#changePwModal")) $("#changePwModal").hidden = true;
  });
}


if ($("#changePwForm")) {
  $("#changePwForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const resEl = $("#changePwResult");
    try {
      const res = await apiCall("/auth/change-password", {
        method: "POST",
        body: JSON.stringify({
          current_password: $("#curPwInput").value,
          new_password: $("#newPwInput").value
        })
      });
      if (resEl) {
        resEl.className = "alert alert-success";
        resEl.textContent = res.message || "Password updated.";
        resEl.hidden = false;
      }
      toast("Password updated.", "success");
      setTimeout(() => {
        if ($("#changePwModal")) $("#changePwModal").hidden = true;
      }, 900);
    } catch (err) {
      if (resEl) {
        resEl.className = "alert alert-error";
        resEl.textContent = err.message;
        resEl.hidden = false;
      }
    }
  });
}


async function loadUsers() {
  const tbody = $("#usersTableBody");
  if (!tbody) return;
  try {
    const res = await apiCall("/users");
    const users = res.data?.users || [];
    if (!users.length) {
      tbody.innerHTML = '<tr class="empty-row"><td colspan="6">No users found.</td></tr>';
      return;
    }
    tbody.innerHTML = users.map(u => {
      const isMgr = u.role === "manager";
      const statusBadge = u.is_active
        ? '<span class="pill pill-good"><i class="dot"></i> Active</span>'
        : '<span class="pill pill-bad"><i class="dot"></i> Disabled</span>';
      const roleBadge = isMgr
        ? '<span class="role-badge role-manager">MANAGER</span>'
        : '<span class="role-badge">USER</span>';
      const actions = isMgr
        ? '<span class="meta-val" style="color:var(--muted);">Protected</span>'
        : `
          <div class="user-row-actions">
            <button type="button" class="btn btn-ghost btn-sm" data-user-reset="${u.id}" data-user-name="${escapeHtml(u.username)}">Reset PW</button>
            <button type="button" class="btn btn-ghost btn-sm" data-user-toggle="${u.id}" data-user-active="${u.is_active ? '1' : '0'}">${u.is_active ? 'Disable' : 'Enable'}</button>
            <button type="button" class="btn btn-ghost btn-sm btn-danger-text" data-user-delete="${u.id}" data-user-name="${escapeHtml(u.username)}">Delete</button>
          </div>
        `;
      return `
        <tr>
          <td>${escapeHtml(u.full_name || u.username)}</td>
          <td><span class="meta-val">${escapeHtml(u.username)}</span></td>
          <td>${roleBadge}</td>
          <td>${statusBadge}</td>
          <td>${escapeHtml(fmtTimestamp(u.last_login_at))}</td>
          <td>${actions}</td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll("[data-user-reset]").forEach(btn => {
      btn.addEventListener("click", () => {
        state.resetTargetUserId = Number(btn.dataset.userReset);
        if ($("#resetPwTitle")) $("#resetPwTitle").textContent = `Reset Password — ${btn.dataset.userName}`;
        if ($("#resetPwInput")) $("#resetPwInput").value = "";
        hideAlert("#resetPwResult");
        if ($("#resetPwModal")) $("#resetPwModal").hidden = false;
      });
    });

    tbody.querySelectorAll("[data-user-toggle]").forEach(btn => {
      btn.addEventListener("click", async () => {
        const id = Number(btn.dataset.userToggle);
        const makeActive = btn.dataset.userActive !== "1";
        try {
          const res = await apiCall(`/users/${id}`, {
            method: "PATCH",
            body: JSON.stringify({ is_active: makeActive })
          });
          toast(res.message || "User updated.", "success");
          loadUsers();
        } catch (err) {
          toast(err.message, "error");
        }
      });
    });

    tbody.querySelectorAll("[data-user-delete]").forEach(btn => {
      btn.addEventListener("click", async () => {
        const id = Number(btn.dataset.userDelete);
        const name = btn.dataset.userName;
        if (!confirm(`Delete user '${name}' permanently?`)) return;
        try {
          const res = await apiCall(`/users/${id}`, { method: "DELETE" });
          toast(res.message || "User deleted.", "success");
          loadUsers();
        } catch (err) {
          toast(err.message, "error");
        }
      });
    });
  } catch (err) {
    tbody.innerHTML = `<tr class="empty-row"><td colspan="6">${escapeHtml(err.message)}</td></tr>`;
  }
}


if ($("#refreshUsersBtn")) {
  $("#refreshUsersBtn").addEventListener("click", loadUsers);
}


if ($("#addUserForm")) {
  $("#addUserForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const resEl = $("#addUserResult");
    const btn = $("#addUserBtn");
    if (btn) btn.disabled = true;
    try {
      const res = await apiCall("/users", {
        method: "POST",
        body: JSON.stringify({
          full_name: $("#newUserName").value.trim(),
          username: $("#newUserUsername").value.trim(),
          password: $("#newUserPassword").value
        })
      });
      $("#addUserForm").reset();
      if (resEl) {
        resEl.className = "alert alert-success";
        resEl.textContent = res.message || "User added.";
        resEl.hidden = false;
      }
      toast(res.message || "User added.", "success");
      loadUsers();
    } catch (err) {
      if (resEl) {
        resEl.className = "alert alert-error";
        resEl.textContent = err.message;
        resEl.hidden = false;
      }
      toast(err.message, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  });
}


if ($("#resetPwCancel")) {
  $("#resetPwCancel").addEventListener("click", () => {
    if ($("#resetPwModal")) $("#resetPwModal").hidden = true;
    state.resetTargetUserId = null;
  });
}


if ($("#resetPwForm")) {
  $("#resetPwForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.resetTargetUserId) return;
    const resEl = $("#resetPwResult");
    try {
      const res = await apiCall(`/users/${state.resetTargetUserId}`, {
        method: "PATCH",
        body: JSON.stringify({ password: $("#resetPwInput").value })
      });
      if (resEl) {
        resEl.className = "alert alert-success";
        resEl.textContent = res.message || "Password reset.";
        resEl.hidden = false;
      }
      toast("Password reset.", "success");
      setTimeout(() => {
        if ($("#resetPwModal")) $("#resetPwModal").hidden = true;
        state.resetTargetUserId = null;
      }, 800);
    } catch (err) {
      if (resEl) {
        resEl.className = "alert alert-error";
        resEl.textContent = err.message;
        resEl.hidden = false;
      }
    }
  });
}


/* ========================================================================== */
/* BOOT                                                                       */
/* ========================================================================== */

(async function init() {

  console.log(
    "=============================================="
  );

  console.log(
    "CHRONOFORGE STARTING..."
  );

  console.log(
    "UI TIME      : 12 HOUR"
  );

  console.log(
    "BACKEND TIME : 24 HOUR"
  );

  console.log(
    "NEXT BELL    : END TIME ONLY"
  );

  console.log(
    "=============================================="
  );


  const user = await loadCurrentUser();
  if (!user) return;


  await refreshStatus();


  await loadActiveSchedule();


  if (user.role === "manager") {
    await loadSettings();
    await loadUsers();
  }


  /*
     Make sure clock/countdown is immediately refreshed.
  */

  tickClock();


  console.log(
    "CHRONOFORGE READY"
  );

})();