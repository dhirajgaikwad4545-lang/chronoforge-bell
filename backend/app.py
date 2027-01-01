# ============================================================================
# CHRONOFORGE — Smart Institutional Bell System
# Flask Backend
#
# COMPLETE CORRECTED VERSION
#
# FIX:
# - Automatically restores missing "day" values for standard 41-row schedule
# - Monday-Friday = 7 periods/day
# - Saturday = 6 periods
# - Sunday = NO BELLS
# - Total = 41 bell rows
# - Saturday 16:00-17:00 is NEVER allowed
# - Lunch 12:00-13:00 is NEVER a bell
# - Backend stores internal time as 24-hour
# - Frontend can display 12-hour time
# - ESP32 receives END_TIME_ONLY trigger mode
# - Existing ESP32 double-bell logic is NOT changed
# ============================================================================

from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    request,
    send_from_directory,
    session
)
from werkzeug.security import check_password_hash, generate_password_hash

import hmac
import os
import re
import json
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import requests

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None


# ============================================================================
# PATHS
# ============================================================================

BACKEND_DIR = os.path.dirname(
    os.path.abspath(__file__)
)

PROJECT_DIR = os.path.dirname(
    BACKEND_DIR
)

FRONTEND_DIR = os.path.join(
    PROJECT_DIR,
    "frontend"
)

UPLOAD_DIR = os.path.join(
    BACKEND_DIR,
    "uploads"
)

DATA_DIR = os.environ.get(
    "DATA_DIR",
    os.path.join(PROJECT_DIR, "data")
)

DB_PATH = os.path.join(
    DATA_DIR,
    "chronoforge.db"
)

os.makedirs(
    FRONTEND_DIR,
    exist_ok=True
)

os.makedirs(
    UPLOAD_DIR,
    exist_ok=True
)

os.makedirs(
    DATA_DIR,
    exist_ok=True
)

MAX_FILE_SIZE = 15 * 1024 * 1024


# ============================================================================
# FLASK
# ============================================================================

app = Flask(__name__)

app.config["MAX_CONTENT_LENGTH"] = MAX_FILE_SIZE


# ============================================================================
# DATABASE
# ============================================================================

db_lock = threading.Lock()


def get_db():

    conn = sqlite3.connect(
        DB_PATH,
        check_same_thread=False
    )

    conn.row_factory = sqlite3.Row

    return conn


def init_db():

    with db_lock:

        conn = get_db()

        cursor = conn.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS schedules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version INTEGER NOT NULL,
                source_filename TEXT,
                items_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                dispatched_at TEXT,
                status TEXT NOT NULL DEFAULT 'saved'
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                level TEXT NOT NULL,
                event TEXT NOT NULL,
                details TEXT
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS device_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                connected_ip TEXT,
                firmware TEXT,
                wifi_status TEXT,
                rssi INTEGER,
                bell_active INTEGER DEFAULT 0,
                time_valid INTEGER DEFAULT 0,
                device_time TEXT,
                schedule_count INTEGER DEFAULT 0,
                schedule_version INTEGER DEFAULT 0,
                last_heartbeat TEXT,
                last_sync TEXT
            )
        """)

        cursor.execute("""
            INSERT OR IGNORE INTO device_state (id) VALUES (1)
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS device_commands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                command_type TEXT NOT NULL,
                payload_json TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                acked_at TEXT,
                result_message TEXT
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                full_name TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                created_by TEXT,
                last_login_at TEXT
            )
        """)

        env_mode = os.environ.get("DEFAULT_CONNECTION_MODE", "cloud").strip().lower()
        if env_mode not in ("cloud", "lan"):
            env_mode = "cloud"

        env_device_key = os.environ.get("DEVICE_API_KEY", "").strip()
        default_device_key = env_device_key or secrets.token_urlsafe(18)

        env_secret_key = os.environ.get("SECRET_KEY", "").strip()
        default_secret_key = env_secret_key or secrets.token_urlsafe(32)

        defaults = {

            "flask_secret_key":
                default_secret_key,

            "connection_mode":
                env_mode,

            "device_api_key":
                default_device_key,

            "device_online_window_seconds":
                "90",

            "esp32_host":
                "192.168.1.100",

            "esp32_port":
                "80",

            "esp32_timeout_seconds":
                "3",

            "bell_test_duration_seconds":
                "5",

            "mock_mode":
                "false"
        }

        for key, value in defaults.items():

            cursor.execute(
                """
                INSERT OR IGNORE INTO settings
                (key, value)
                VALUES (?, ?)
                """,
                (
                    key,
                    value
                )
            )

        conn.commit()

        # Optional manager bootstrap via environment variables (Render)
        mgr_user = os.environ.get("MANAGER_USERNAME", "").strip().lower()
        mgr_pass = os.environ.get("MANAGER_PASSWORD", "")
        mgr_name = os.environ.get("MANAGER_FULL_NAME", "Manager").strip() or "Manager"
        if mgr_user and mgr_pass:
            existing_mgr = cursor.execute(
                "SELECT id FROM users WHERE role = 'manager' LIMIT 1"
            ).fetchone()
            if existing_mgr is None:
                cursor.execute(
                    """
                    INSERT OR IGNORE INTO users
                    (username, full_name, password_hash, role, is_active, created_at, created_by)
                    VALUES (?, ?, ?, 'manager', 1, ?, 'env')
                    """,
                    (
                        mgr_user,
                        mgr_name,
                        generate_password_hash(mgr_pass),
                        datetime.now().astimezone().isoformat(timespec="seconds")
                    )
                )
                conn.commit()

        conn.close()


init_db()


# Configure Flask session security
def _load_secret_key():
    env_key = os.environ.get("SECRET_KEY", "").strip()
    if env_key:
        return env_key
    conn = get_db()
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'flask_secret_key'"
    ).fetchone()
    conn.close()
    if row and row["value"]:
        return row["value"]
    return secrets.token_urlsafe(32)


app.secret_key = _load_secret_key()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.environ.get("RENDER", "").strip().lower() in ("true", "1")
    or os.environ.get("FORCE_SECURE_COOKIE", "").strip().lower() in ("true", "1")
)
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)


# ============================================================================
# HELPERS
# ============================================================================

def now_iso():

    return datetime.now().astimezone().isoformat(
        timespec="seconds"
    )


def log_event(
    level,
    event,
    details=""
):

    try:

        with db_lock:

            conn = get_db()

            conn.execute(
                """
                INSERT INTO logs
                (timestamp, level, event, details)
                VALUES (?, ?, ?, ?)
                """,
                (
                    now_iso(),
                    level,
                    event,
                    details
                )
            )

            conn.commit()

            conn.close()

    except Exception:

        pass


def get_setting(
    key,
    default=None
):

    conn = get_db()

    row = conn.execute(
        """
        SELECT value
        FROM settings
        WHERE key = ?
        """,
        (key,)
    ).fetchone()

    conn.close()

    if row is None:

        return default

    return row["value"]


def set_setting(
    key,
    value
):

    with db_lock:

        conn = get_db()

        conn.execute(
            """
            INSERT INTO settings
            (key, value)
            VALUES (?, ?)
            ON CONFLICT(key)
            DO UPDATE SET value = excluded.value
            """,
            (
                key,
                str(value)
            )
        )

        conn.commit()

        conn.close()


def bool_setting(value):

    return str(value).strip().lower() in (
        "true",
        "1",
        "yes",
        "on"
    )


IS_CLOUD_HOST = (
    os.environ.get("RENDER", "").strip().lower() in ("true", "1")
    or os.environ.get("CLOUD_ONLY", "").strip().lower() in ("true", "1")
)


def get_connection_mode():
    if IS_CLOUD_HOST:
        return "cloud"
    mode = str(get_setting("connection_mode", "cloud")).strip().lower()
    return mode if mode in ("cloud", "lan") else "cloud"


def get_effective_device_api_key():
    env_key = os.environ.get("DEVICE_API_KEY", "").strip()
    if env_key:
        return env_key
    return str(get_setting("device_api_key", "")).strip()


def require_device_auth():
    expected = get_effective_device_api_key()
    if not expected:
        return False
    provided = (
        request.headers.get("X-Device-Key", "")
        or request.args.get("key", "")
    ).strip()
    if not provided:
        return False
    return hmac.compare_digest(provided, expected)


USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")

PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/setup",
}

MANAGER_ONLY_API_PATHS = {
    "/api/settings",
    "/api/schedule/clear",
    "/api/users",
}


def serialize_user(row):
    if row is None:
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "full_name": row["full_name"] or row["username"],
        "role": row["role"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
        "created_by": row["created_by"] or "",
        "last_login_at": row["last_login_at"]
    }


def manager_exists():
    conn = get_db()
    row = conn.execute(
        "SELECT id FROM users WHERE role = 'manager' LIMIT 1"
    ).fetchone()
    conn.close()
    return row is not None


def get_current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM users WHERE id = ?",
        (uid,)
    ).fetchone()
    conn.close()
    if row is None or not row["is_active"]:
        session.clear()
        return None
    return serialize_user(row)


@app.before_request
def enforce_auth():
    path = request.path

    # Device polling endpoints use X-Device-Key auth
    if path.startswith("/api/device/"):
        return None

    # Public static / login assets
    if path in ("/login", "/style.css", "/favicon.ico"):
        return None

    # Public API routes
    if path in PUBLIC_API_PATHS:
        return None

    user = get_current_user()

    # Protect API routes
    if path.startswith("/api/"):
        if user is None:
            return jsonify({
                "success": False,
                "message": "Authentication required. Please sign in."
            }), 401
        if (
            path in MANAGER_ONLY_API_PATHS
            or path.startswith("/api/users/")
        ) and user["role"] != "manager":
            return jsonify({
                "success": False,
                "message": "Manager permission required."
            }), 403
        return None

    # Protect dashboard page (and direct /index.html access)
    if path in ("/", "/index.html"):
        if user is None:
            return redirect("/login")

    return None


def get_device_state():
    conn = get_db()
    row = conn.execute("SELECT * FROM device_state WHERE id = 1").fetchone()
    conn.close()
    if row is None:
        return {}
    return dict(row)


def is_device_heartbeat_fresh(last_heartbeat_iso):
    if not last_heartbeat_iso:
        return False
    try:
        hb = datetime.fromisoformat(last_heartbeat_iso)
        if hb.tzinfo is None:
            hb = hb.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        age = (now - hb.astimezone(timezone.utc)).total_seconds()
        try:
            window = float(get_setting("device_online_window_seconds", "90"))
        except Exception:
            window = 90.0
        return age <= max(15.0, window)
    except Exception:
        return False


def queue_device_command(command_type, payload=None):
    with db_lock:
        conn = get_db()
        cursor = conn.execute(
            """
            INSERT INTO device_commands
            (command_type, payload_json, status, created_at)
            VALUES (?, ?, 'pending', ?)
            """,
            (
                command_type,
                json.dumps(payload or {}),
                now_iso()
            )
        )
        cmd_id = cursor.lastrowid
        conn.commit()
        conn.close()
    return cmd_id


def get_next_pending_command():
    conn = get_db()
    row = conn.execute(
        """
        SELECT *
        FROM device_commands
        WHERE status = 'pending'
        ORDER BY id ASC
        LIMIT 1
        """
    ).fetchone()
    conn.close()
    if row is None:
        return None
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except Exception:
        payload = {}
    return {
        "id": row["id"],
        "type": row["command_type"],
        "payload": payload,
        "created_at": row["created_at"]
    }


def mark_command_acked(cmd_id, result_message="ok"):
    with db_lock:
        conn = get_db()
        conn.execute(
            """
            UPDATE device_commands
            SET status = 'acked',
                acked_at = ?,
                result_message = ?
            WHERE id = ?
            """,
            (now_iso(), str(result_message)[:200], int(cmd_id))
        )
        conn.commit()
        conn.close()


def mark_schedule_dispatched(version):
    with db_lock:
        conn = get_db()
        conn.execute(
            """
            UPDATE schedules
            SET status = 'dispatched',
                dispatched_at = ?
            WHERE version = ?
            """,
            (now_iso(), int(version))
        )
        conn.commit()
        conn.close()


# ============================================================================
# TIME FUNCTIONS
# ============================================================================

def normalize_time(value):

    if value is None:

        return None

    value = str(value).strip().upper()

    value = re.sub(
        r"\s+",
        " ",
        value
    )

    value = value.replace(
        ".",
        ":"
    )

    # ------------------------------------------------------------------------
    # 12-HOUR TIME
    # ------------------------------------------------------------------------

    match = re.match(
        r"^(\d{1,2})\s*:\s*(\d{2})\s*(AM|PM)$",
        value
    )

    if match:

        hour = int(
            match.group(1)
        )

        minute = int(
            match.group(2)
        )

        meridiem = match.group(3)

        if not (1 <= hour <= 12):

            return None

        if not (0 <= minute <= 59):

            return None

        if meridiem == "AM":

            if hour == 12:

                hour = 0

        else:

            if hour != 12:

                hour += 12

        return f"{hour:02d}:{minute:02d}"

    # ------------------------------------------------------------------------
    # 24-HOUR TIME
    # ------------------------------------------------------------------------

    match = re.match(
        r"^(\d{1,2})\s*:\s*(\d{2})(?::\s*\d{2})?$",
        value
    )

    if match:

        hour = int(
            match.group(1)
        )

        minute = int(
            match.group(2)
        )

        if not (0 <= hour <= 23):

            return None

        if not (0 <= minute <= 59):

            return None

        return f"{hour:02d}:{minute:02d}"

    return None


def time_to_minutes(value):

    normalized = normalize_time(
        value
    )

    if not normalized:

        return None

    hour, minute = map(
        int,
        normalized.split(":")
    )

    return (
        hour * 60
        + minute
    )


def format_12_hour(value):

    normalized = normalize_time(
        value
    )

    if not normalized:

        return value

    hour, minute = map(
        int,
        normalized.split(":")
    )

    meridiem = (
        "AM"
        if hour < 12
        else "PM"
    )

    display_hour = hour % 12

    if display_hour == 0:

        display_hour = 12

    return (
        f"{display_hour}:"
        f"{minute:02d} "
        f"{meridiem}"
    )


# ============================================================================
# DAYS
# ============================================================================

DAY_NAMES = [

    "MONDAY",
    "TUESDAY",
    "WEDNESDAY",
    "THURSDAY",
    "FRIDAY",
    "SATURDAY",
    "SUNDAY"
]


BELL_DAYS = [

    "MONDAY",
    "TUESDAY",
    "WEDNESDAY",
    "THURSDAY",
    "FRIDAY",
    "SATURDAY"
]


WEEKDAY_DAYS = [

    "MONDAY",
    "TUESDAY",
    "WEDNESDAY",
    "THURSDAY",
    "FRIDAY"
]


# ============================================================================
# FIXED PERIODS
#
# MONDAY-FRIDAY:
#
# P1 09:00-10:00
# P2 10:00-11:00
# P3 11:00-12:00
# LUNCH 12:00-13:00
# P4 13:00-14:00
# P5 14:00-15:00
# P6 15:00-16:00
# P7 16:00-17:00
#
# SATURDAY:
#
# P1 09:00-10:00
# P2 10:00-11:00
# P3 11:00-12:00
# LUNCH 12:00-13:00
# P4 13:00-14:00
# P5 14:00-15:00
# P6 15:00-16:00
#
# SATURDAY P7 DOES NOT EXIST.
# ============================================================================

WEEKDAY_PERIODS = [

    {
        "period": "1",
        "start": "09:00",
        "end": "10:00",
        "label": "Period 1"
    },

    {
        "period": "2",
        "start": "10:00",
        "end": "11:00",
        "label": "Period 2"
    },

    {
        "period": "3",
        "start": "11:00",
        "end": "12:00",
        "label": "Period 3"
    },

    {
        "period": "4",
        "start": "13:00",
        "end": "14:00",
        "label": "Period 4"
    },

    {
        "period": "5",
        "start": "14:00",
        "end": "15:00",
        "label": "Period 5"
    },

    {
        "period": "6",
        "start": "15:00",
        "end": "16:00",
        "label": "Period 6"
    },

    {
        "period": "7",
        "start": "16:00",
        "end": "17:00",
        "label": "Period 7"
    }
]


SATURDAY_PERIODS = [

    {
        "period": "1",
        "start": "09:00",
        "end": "10:00",
        "label": "Period 1"
    },

    {
        "period": "2",
        "start": "10:00",
        "end": "11:00",
        "label": "Period 2"
    },

    {
        "period": "3",
        "start": "11:00",
        "end": "12:00",
        "label": "Period 3"
    },

    {
        "period": "4",
        "start": "13:00",
        "end": "14:00",
        "label": "Period 4"
    },

    {
        "period": "5",
        "start": "14:00",
        "end": "15:00",
        "label": "Period 5"
    },

    {
        "period": "6",
        "start": "15:00",
        "end": "16:00",
        "label": "Period 6"
    }
]


# ============================================================================
# STANDARD 41-ROW STRUCTURE
# ============================================================================

def expected_week_structure():

    structure = []

    for day in WEEKDAY_DAYS:

        for period in WEEKDAY_PERIODS:

            structure.append({
                "day": day,
                "period": period["period"],
                "start": period["start"],
                "end": period["end"],
                "label": period["label"],
                "tone": "Short Ring"
            })

    for period in SATURDAY_PERIODS:

        structure.append({
            "day": "SATURDAY",
            "period": period["period"],
            "start": period["start"],
            "end": period["end"],
            "label": period["label"],
            "tone": "Short Ring"
        })

    return structure


EXPECTED_41_ROWS = expected_week_structure()


# ============================================================================
# RESTORE MISSING DAYS
#
# THIS IS THE MAIN FIX.
#
# If frontend sends exactly 41 rows but "day" is missing, the backend
# restores day names based on the standard 41-row order.
# ============================================================================

def restore_missing_days(items):

    if not isinstance(
        items,
        list
    ):

        return items, False

    if len(items) != 41:

        return items, False

    restored = []

    changed = False

    for index, item in enumerate(items):

        if not isinstance(
            item,
            dict
        ):

            restored.append(item)

            continue

        new_item = dict(item)

        current_day = str(
            new_item.get(
                "day",
                ""
            )
        ).strip().upper()

        expected_day = EXPECTED_41_ROWS[index]["day"]

        # --------------------------------------------------------------------
        # Restore missing day
        # --------------------------------------------------------------------

        if not current_day:

            new_item["day"] = expected_day

            changed = True

        else:

            new_item["day"] = current_day

        # --------------------------------------------------------------------
        # Restore missing period if possible
        # --------------------------------------------------------------------

        current_period = str(
            new_item.get(
                "period",
                ""
            )
        ).strip()

        if not current_period:

            new_item["period"] = (
                EXPECTED_41_ROWS[index]["period"]
            )

            changed = True

        # --------------------------------------------------------------------
        # Restore missing times if possible
        # --------------------------------------------------------------------

        current_start = new_item.get(
            "start",
            ""
        )

        current_end = new_item.get(
            "end",
            ""
        )

        if not normalize_time(
            current_start
        ):

            new_item["start"] = (
                EXPECTED_41_ROWS[index]["start"]
            )

            changed = True

        if not normalize_time(
            current_end
        ):

            new_item["end"] = (
                EXPECTED_41_ROWS[index]["end"]
            )

            changed = True

        # --------------------------------------------------------------------
        # Restore missing label
        # --------------------------------------------------------------------

        current_label = str(
            new_item.get(
                "label",
                ""
            )
        ).strip()

        if not current_label:

            new_item["label"] = (
                EXPECTED_41_ROWS[index]["label"]
            )

            changed = True

        # --------------------------------------------------------------------
        # Restore tone
        # --------------------------------------------------------------------

        if not str(
            new_item.get(
                "tone",
                ""
            )
        ).strip():

            new_item["tone"] = "Short Ring"

            changed = True

        restored.append(
            new_item
        )

    return restored, changed


# ============================================================================
# FORCE STANDARD WEEKLY STRUCTURE
#
# Used when PDF extraction has created the correct 41-row count but the
# frontend/backend receives incomplete fields.
# ============================================================================

def enforce_standard_41_row_structure(items):

    if not isinstance(
        items,
        list
    ):

        return items

    if len(items) != 41:

        return items

    normalized = []

    for index, item in enumerate(items):

        source = {}

        if isinstance(
            item,
            dict
        ):

            source = item

        expected = EXPECTED_41_ROWS[index]

        normalized.append({

            "day":
                expected["day"],

            "period":
                str(
                    source.get(
                        "period",
                        expected["period"]
                    )
                ).strip()
                or expected["period"],

            "start":
                normalize_time(
                    source.get(
                        "start",
                        expected["start"]
                    )
                )
                or expected["start"],

            "end":
                normalize_time(
                    source.get(
                        "end",
                        expected["end"]
                    )
                )
                or expected["end"],

            "label":
                str(
                    source.get(
                        "label",
                        expected["label"]
                    )
                ).strip()
                or expected["label"],

            "tone":
                str(
                    source.get(
                        "tone",
                        "Short Ring"
                    )
                ).strip()
                or "Short Ring"
        })

    return normalized


# ============================================================================
# PDF TEXT NORMALIZATION
# ============================================================================

def normalize_pdf_text(text):

    if not text:

        return ""

    text = text.replace(
        "\u00a0",
        " "
    )

    text = text.replace(
        "\u2013",
        "-"
    )

    text = text.replace(
        "\u2014",
        "-"
    )

    text = text.replace(
        "\u2212",
        "-"
    )

    text = text.replace(
        "\r",
        "\n"
    )

    text = re.sub(
        r"[ \t]+",
        " ",
        text
    )

    text = re.sub(
        r"\n{3,}",
        "\n\n",
        text
    )

    return text.strip()


# ============================================================================
# PDF DAY DETECTION
# ============================================================================

def detect_days_from_pdf(text):

    found_days = []

    upper = text.upper()

    for day in DAY_NAMES:

        if re.search(
            rf"\b{day}\b",
            upper
        ):

            found_days.append(
                day
            )

    return found_days


# ============================================================================
# PDF PERIOD DETECTION
# ============================================================================

def detect_period_numbers(text):

    found = []

    upper = text.upper()

    patterns = [

        r"\bPERIOD\s*[-:]?\s*([1-7])\b",

        r"\bP\s*[-:]?\s*([1-7])\b",

        r"\bP([1-7])\b"
    ]

    for pattern in patterns:

        for match in re.finditer(
            pattern,
            upper
        ):

            number = int(
                match.group(1)
            )

            if number not in found:

                found.append(
                    number
                )

    found.sort()

    return found


# ============================================================================
# PDF TIME RANGE DETECTION
# ============================================================================

def detect_time_ranges(text):

    ranges = []

    pattern = re.compile(
        r"""
        (\d{1,2}\s*:\s*\d{2}
        \s*(?:AM|PM)?)

        \s*
        [-–—]
        \s*

        (\d{1,2}\s*:\s*\d{2}
        \s*(?:AM|PM)?)
        """,
        re.I | re.X
    )

    for match in re.finditer(
        pattern,
        text
    ):

        start_raw = match.group(1)

        end_raw = match.group(2)

        start = normalize_time(
            start_raw
        )

        end = normalize_time(
            end_raw
        )

        if start and end:

            ranges.append(
                (
                    start,
                    end
                )
            )

    return ranges


# ============================================================================
# MAP DETECTED RANGES
# ============================================================================

def map_detected_ranges_to_periods(
    detected_ranges
):

    result = []

    all_periods = (
        WEEKDAY_PERIODS
        + SATURDAY_PERIODS
    )

    for start, end in detected_ranges:

        start_minutes = time_to_minutes(
            start
        )

        end_minutes = time_to_minutes(
            end
        )

        if start_minutes is None:

            continue

        if end_minutes is None:

            continue

        # Lunch is never a bell period.

        if (
            start_minutes == 720
            and end_minutes == 780
        ):

            continue

        for fixed in all_periods:

            fixed_start = time_to_minutes(
                fixed["start"]
            )

            fixed_end = time_to_minutes(
                fixed["end"]
            )

            if (
                start_minutes == fixed_start
                and end_minutes == fixed_end
            ):

                result.append(
                    dict(fixed)
                )

                break

    unique = []

    seen = set()

    for item in result:

        key = (
            item["period"],
            item["start"],
            item["end"]
        )

        if key not in seen:

            seen.add(
                key
            )

            unique.append(
                item
            )

    unique.sort(
        key=lambda x:
        (
            time_to_minutes(
                x["start"]
            ),
            int(
                x["period"]
            )
        )
    )

    return unique


# ============================================================================
# GET PERIODS FOR DAY
# ============================================================================

def get_periods_for_day(day):

    day = str(
        day
    ).strip().upper()

    if day == "SATURDAY":

        return [
            dict(period)
            for period in SATURDAY_PERIODS
        ]

    if day in WEEKDAY_DAYS:

        return [
            dict(period)
            for period in WEEKDAY_PERIODS
        ]

    return []


# ============================================================================
# BUILD ONE DAY
# ============================================================================

def build_day_timetable(day):

    day = str(
        day
    ).strip().upper()

    periods = get_periods_for_day(
        day
    )

    items = []

    for period in periods:

        items.append({

            "day":
                day,

            "period":
                period["period"],

            "start":
                period["start"],

            "end":
                period["end"],

            "label":
                period["label"],

            "tone":
                "Short Ring"
        })

    return items


# ============================================================================
# BUILD FULL WEEKLY TIMETABLE
# ============================================================================

def build_weekly_timetable(
    detected_days=None
):

    items = []

    # Monday-Friday

    for day in WEEKDAY_DAYS:

        items.extend(
            build_day_timetable(
                day
            )
        )

    # Saturday - ONLY SIX PERIODS

    items.extend(
        build_day_timetable(
            "SATURDAY"
        )
    )

    # Sunday deliberately excluded.

    return items


# ============================================================================
# PDF EXTRACTION
# ============================================================================

def extract_timetable(filepath):

    if PdfReader is None:

        raise RuntimeError(
            "pypdf is not installed. "
            "Run: pip install pypdf"
        )

    reader = PdfReader(
        filepath
    )

    all_pages = []

    for page_number, page in enumerate(
        reader.pages,
        start=1
    ):

        try:

            text = page.extract_text(
                extraction_mode="layout"
            )

        except TypeError:

            text = page.extract_text()

        except Exception:

            text = ""

        if not text:

            text = ""

        text = normalize_pdf_text(
            text
        )

        if text:

            all_pages.append(
                f"PAGE {page_number}\n{text}"
            )

    full_text = "\n".join(
        all_pages
    )

    if not full_text.strip():

        raise RuntimeError(
            "The PDF contains no readable text. "
            "Please upload a text-based timetable PDF."
        )

    upper_text = full_text.upper()

    # ------------------------------------------------------------------------
    # DETECTION
    # ------------------------------------------------------------------------

    detected_days = detect_days_from_pdf(
        full_text
    )

    detected_periods = detect_period_numbers(
        full_text
    )

    detected_ranges = detect_time_ranges(
        full_text
    )

    mapped_periods = map_detected_ranges_to_periods(
        detected_ranges
    )

    warnings = []

    # ------------------------------------------------------------------------
    # TIMETABLE VALIDATION
    # ------------------------------------------------------------------------

    if "WEEKLY TIMETABLE" not in upper_text:

        if "TIMETABLE" not in upper_text:

            warnings.append(
                "The PDF does not contain the word "
                "'TIMETABLE'. Fixed weekly timetable "
                "structure was used."
            )

    # ------------------------------------------------------------------------
    # DAY DETECTION
    # ------------------------------------------------------------------------

    detected_bell_days = [

        day

        for day in detected_days

        if day in BELL_DAYS
    ]

    missing_days = [

        day

        for day in BELL_DAYS

        if day not in detected_bell_days
    ]

    if not detected_bell_days:

        warnings.append(
            "No Monday-Saturday weekday names were "
            "detected. Full Monday-Saturday timetable "
            "was created using the fixed structure."
        )

    elif missing_days:

        warnings.append(
            "The following weekday(s) were not directly "
            "detected in the PDF: "
            + ", ".join(missing_days)
            + ". Fixed Monday-Saturday timetable "
              "was still created."
        )

    # ------------------------------------------------------------------------
    # TIME DETECTION
    # ------------------------------------------------------------------------

    if not detected_ranges:

        warnings.append(
            "Time ranges were not detected as complete "
            "PDF ranges. Fixed timetable slots were used."
        )

    # ------------------------------------------------------------------------
    # PERIOD DETECTION
    # ------------------------------------------------------------------------

    if not detected_periods:

        warnings.append(
            "Period numbers were not detected directly. "
            "Fixed Period 1 to Period 7 structure was used "
            "for Monday-Friday and Period 1 to Period 6 "
            "for Saturday."
        )

    # ------------------------------------------------------------------------
    # SATURDAY VALIDATION
    # ------------------------------------------------------------------------

    saturday_period_7_exists = False

    for period in mapped_periods:

        if (
            period["period"] == "7"
            and period["start"] == "16:00"
            and period["end"] == "17:00"
        ):

            saturday_period_7_exists = True

            break

    if saturday_period_7_exists:

        warnings.append(
            "A 4:00 PM-5:00 PM Period 7 slot was found "
            "in the PDF, but it was removed for Saturday "
            "because Saturday college ends at 4:00 PM."
        )

    # ------------------------------------------------------------------------
    # SUNDAY
    # ------------------------------------------------------------------------

    sunday_detected = (
        "SUNDAY" in detected_days
    )

    if sunday_detected:

        warnings.append(
            "Sunday detected as NO BELLS. "
            "No Sunday bell rows were created."
        )

    else:

        warnings.append(
            "Sunday was not detected. "
            "Sunday remains configured as NO BELLS."
        )

    # ------------------------------------------------------------------------
    # LUNCH
    # ------------------------------------------------------------------------

    lunch_found = False

    lunch_patterns = [

        r"\b12\s*:\s*00\s*PM\s*[-–—]\s*1\s*:\s*00\s*PM\b",

        r"\b12\s*:\s*00\s*[-–—]\s*1\s*:\s*00\b",

        r"\bLUNCH\s+BREAK\b",

        r"\bLUNCH\b"
    ]

    for pattern in lunch_patterns:

        if re.search(
            pattern,
            upper_text,
            re.I
        ):

            lunch_found = True

            break

    if not lunch_found:

        warnings.append(
            "Lunch break text was not detected. "
            "12:00 PM-1:00 PM was still excluded "
            "from bell scheduling."
        )

    # ------------------------------------------------------------------------
    # BUILD FULL WEEK
    # ------------------------------------------------------------------------

    items = build_weekly_timetable(
        detected_days
    )

    # Make absolutely certain the generated timetable has the standard
    # 41 rows.

    items = enforce_standard_41_row_structure(
        items
    )

    # ------------------------------------------------------------------------
    # WEEKLY COUNTS
    # ------------------------------------------------------------------------

    day_counts = {}

    for day in BELL_DAYS:

        day_counts[day] = len([

            x

            for x in items

            if x["day"] == day
        ])

    # ------------------------------------------------------------------------
    # FINAL RESULT
    # ------------------------------------------------------------------------

    return {

        "items":
            items,

        "warnings":
            warnings,

        "strategy_used":
            "fixed weekly timetable with "
            "Monday-Friday 7 periods and "
            "Saturday 6 periods",

        "detected_days":
            detected_days,

        "detected_periods":
            detected_periods,

        "detected_time_ranges":
            [

                {
                    "start":
                        start,

                    "end":
                        end
                }

                for start, end
                in detected_ranges
            ],

        "mapped_periods":
            mapped_periods,

        "weekly_summary": {

            "Monday":
                day_counts["MONDAY"],

            "Tuesday":
                day_counts["TUESDAY"],

            "Wednesday":
                day_counts["WEDNESDAY"],

            "Thursday":
                day_counts["THURSDAY"],

            "Friday":
                day_counts["FRIDAY"],

            "Saturday":
                day_counts["SATURDAY"],

            "Sunday":
                0,

            "total_bell_rows":
                len(items),

            "expected_total":
                41
        },

        "saturday": {

            "enabled":
                True,

            "periods":
                6,

            "college_start":
                "09:00",

            "college_end":
                "16:00",

            "extra_4_to_5_removed":
                True
        },

        "sunday": {

            "enabled":
                False,

            "status":
                "NO BELLS"
        },

        "lunch_break": {

            "start":
                "12:00",

            "end":
                "13:00"
        }
    }


# ============================================================================
# SCHEDULE VALIDATION
# ============================================================================

def validate_schedule_items(
    items
):

    errors = []

    if not isinstance(
        items,
        list
    ):

        return [{

            "row":
                0,

            "message":
                "Schedule items must be a list."
        }]

    # ------------------------------------------------------------------------
    # MAIN FIX
    #
    # If this is exactly the standard 41-row timetable, restore missing
    # day/period/time/label fields before validation.
    # ------------------------------------------------------------------------

    items, restored = restore_missing_days(
        items
    )

    if restored:

        log_event(
            "INFO",
            "Missing schedule fields restored",
            "Standard 41-row weekly structure was automatically restored."
        )

    previous_by_day = {}

    for index, item in enumerate(
        items
    ):

        row_number = index + 1

        if not isinstance(
            item,
            dict
        ):

            errors.append({

                "row":
                    row_number,

                "message":
                    f"Row {row_number}: "
                    f"Invalid schedule row."
            })

            continue

        # --------------------------------------------------------------------
        # DAY
        # --------------------------------------------------------------------

        day = str(
            item.get(
                "day",
                ""
            )
        ).strip().upper()

        if not day:

            errors.append({

                "row":
                    row_number,

                "message":
                    f"Row {row_number}: Day is required."
            })

        elif day not in BELL_DAYS:

            errors.append({

                "row":
                    row_number,

                "message":
                    f"Row {row_number}: Invalid day "
                    f"'{day}'. Sunday is NO BELLS."
            })

        # --------------------------------------------------------------------
        # PERIOD
        # --------------------------------------------------------------------

        period = str(
            item.get(
                "period",
                ""
            )
        ).strip()

        if not period:

            errors.append({

                "row":
                    row_number,

                "message":
                    f"Row {row_number}: "
                    f"Period is required."
            })

        # --------------------------------------------------------------------
        # SATURDAY PERIOD 7 BLOCK
        # --------------------------------------------------------------------

        if day == "SATURDAY":

            if (
                period == "7"
                or (
                    normalize_time(
                        item.get(
                            "start",
                            ""
                        )
                    ) == "16:00"
                    and
                    normalize_time(
                        item.get(
                            "end",
                            ""
                        )
                    ) == "17:00"
                )
            ):

                errors.append({

                    "row":
                        row_number,

                    "message":
                        "Saturday Period 7 "
                        "(4:00 PM-5:00 PM) is not allowed. "
                        "Saturday college ends at 4:00 PM."
                })

        # --------------------------------------------------------------------
        # LABEL
        # --------------------------------------------------------------------

        label = str(
            item.get(
                "label",
                ""
            )
        ).strip()

        if not label:

            errors.append({

                "row":
                    row_number,

                "message":
                    f"Row {row_number}: "
                    f"Activity is required."
            })

        # --------------------------------------------------------------------
        # TIMES
        # --------------------------------------------------------------------

        start_raw = item.get(
            "start",
            ""
        )

        end_raw = item.get(
            "end",
            ""
        )

        start = normalize_time(
            start_raw
        )

        end = normalize_time(
            end_raw
        )

        if not start:

            errors.append({

                "row":
                    row_number,

                "message":
                    f"Row {row_number}: "
                    f"Invalid start time "
                    f"'{start_raw}'."
            })

        if not end:

            errors.append({

                "row":
                    row_number,

                "message":
                    f"Row {row_number}: "
                    f"Invalid end time "
                    f"'{end_raw}'."
            })

        if start and end:

            start_minutes = time_to_minutes(
                start
            )

            end_minutes = time_to_minutes(
                end
            )

            if end_minutes <= start_minutes:

                errors.append({

                    "row":
                        row_number,

                    "message":
                        f"Row {row_number}: "
                        f"End time must be after "
                        f"start time."
                })

            # ----------------------------------------------------------------
            # LUNCH CANNOT BE A BELL
            # ----------------------------------------------------------------

            if (
                start_minutes == 720
                and end_minutes == 780
            ):

                errors.append({

                    "row":
                        row_number,

                    "message":
                        f"Row {row_number}: "
                        f"12:00 PM-1:00 PM is lunch break "
                        f"and cannot be a bell."
                })

            # ----------------------------------------------------------------
            # SATURDAY MUST END BY 4 PM
            # ----------------------------------------------------------------

            if day == "SATURDAY":

                if end_minutes > 960:

                    errors.append({

                        "row":
                            row_number,

                        "message":
                            f"Row {row_number}: "
                            f"Saturday schedule cannot extend "
                            f"after 4:00 PM."
                    })

            # ----------------------------------------------------------------
            # OVERLAP CHECK
            # ----------------------------------------------------------------

            if day:

                previous_end = previous_by_day.get(
                    day
                )

                if (
                    previous_end is not None
                    and start_minutes < previous_end
                ):

                    errors.append({

                        "row":
                            row_number,

                        "message":
                            f"Row {row_number}: "
                            f"Schedule times overlap "
                            f"previous row on {day}."
                    })

                previous_by_day[day] = end_minutes

    return errors


# ============================================================================
# CLEAN SCHEDULE
# ============================================================================

def clean_schedule_items(
    items
):

    # ------------------------------------------------------------------------
    # MAIN SAFETY FIX
    #
    # If 41 rows are present, enforce exact standard weekly day mapping.
    # This guarantees the day field cannot disappear.
    # ------------------------------------------------------------------------

    if (
        isinstance(items, list)
        and len(items) == 41
    ):

        items = enforce_standard_41_row_structure(
            items
        )

    cleaned = []

    for item in items:

        if not isinstance(
            item,
            dict
        ):

            continue

        start = normalize_time(
            item.get(
                "start"
            )
        )

        end = normalize_time(
            item.get(
                "end"
            )
        )

        day = str(
            item.get(
                "day",
                ""
            )
        ).strip().upper()

        period = str(
            item.get(
                "period",
                ""
            )
        ).strip()

        label = str(
            item.get(
                "label",
                ""
            )
        ).strip()

        # --------------------------------------------------------------------
        # NEVER ALLOW SUNDAY
        # --------------------------------------------------------------------

        if day == "SUNDAY":

            continue

        # --------------------------------------------------------------------
        # NEVER ALLOW SATURDAY PERIOD 7
        # --------------------------------------------------------------------

        if (
            day == "SATURDAY"
            and (
                period == "7"
                or (
                    start == "16:00"
                    and end == "17:00"
                )
            )
        ):

            continue

        # --------------------------------------------------------------------
        # NEVER ALLOW LUNCH
        # --------------------------------------------------------------------

        if (
            start == "12:00"
            and end == "13:00"
        ):

            continue

        cleaned.append({

            "day":
                day,

            "period":
                period,

            "start":
                start,

            "end":
                end,

            "label":
                label,

            "tone":
                str(
                    item.get(
                        "tone",
                        "Short Ring"
                    )
                ).strip()
                or "Short Ring"
        })

    return cleaned


# ============================================================================
# ESP32 CLIENT
# ============================================================================

class ESP32Client:

    def __init__(self):

        self.refresh()

    def refresh(self):

        self.host = get_setting(
            "esp32_host",
            "192.168.1.100"
        )

        self.port = get_setting(
            "esp32_port",
            "80"
        )

        try:

            self.timeout = float(
                get_setting(
                    "esp32_timeout_seconds",
                    "3"
                )
            )

        except Exception:

            self.timeout = 3.0

    def base_url(self):

        self.refresh()

        return (
            f"http://{self.host}:{self.port}"
        )

    def status(self):

        mode = get_connection_mode()

        if bool_setting(
            get_setting(
                "mock_mode",
                "false"
            )
        ):

            return {

                "connected":
                    True,

                "mode":
                    mode,

                "ip":
                    self.host,

                "firmware":
                    "ChronoForge Mock",

                "last_handshake":
                    now_iso()
            }

        if mode == "cloud":

            state = get_device_state()
            last_hb = state.get("last_heartbeat")
            connected = is_device_heartbeat_fresh(last_hb)

            return {

                "connected":
                    connected,

                "mode":
                    "cloud",

                "ip":
                    state.get("connected_ip") or "—",

                "firmware":
                    state.get("firmware") or "ChronoForge ESP8266",

                "wifi":
                    state.get("wifi_status") or ("connected" if connected else "offline"),

                "rssi":
                    state.get("rssi"),

                "bell_active":
                    bool(state.get("bell_active")),

                "time_valid":
                    bool(state.get("time_valid")),

                "device_time":
                    state.get("device_time"),

                "schedule_count":
                    state.get("schedule_count", 0),

                "schedule_version":
                    state.get("schedule_version", 0),

                "last_handshake":
                    last_hb,

                "last_sync":
                    state.get("last_sync")
            }

        try:

            response = requests.get(
                self.base_url()
                + "/status",
                timeout=self.timeout
            )

            if response.ok:

                try:

                    data = response.json()

                except Exception:

                    data = {}

                return {

                    "connected":
                        True,

                    "mode":
                        "lan",

                    "ip":
                        data.get(
                            "ip",
                            self.host
                        ),

                    "firmware":
                        data.get(
                            "firmware",
                            data.get("device", "ChronoForge ESP8266")
                        ),

                    "wifi":
                        data.get("wifi", "connected"),

                    "bell_active":
                        bool(data.get("bell_active")),

                    "time_valid":
                        bool(data.get("time_valid")),

                    "schedule_count":
                        data.get("schedule_count", 0),

                    "schedule_version":
                        data.get("schedule_version", 0),

                    "last_handshake":
                        now_iso()
                }

        except Exception:

            pass

        return {

            "connected":
                False,

            "mode":
                "lan",

            "ip":
                self.host,

            "firmware":
                "—",

            "last_handshake":
                None
        }

    def send_schedule(
        self,
        items,
        version=None
    ):

        mode = get_connection_mode()

        if bool_setting(
            get_setting(
                "mock_mode",
                "false"
            )
        ):

            return {

                "success":
                    True,

                "queued":
                    False,

                "mode":
                    mode,

                "message":
                    "Weekly schedule accepted "
                    "in mock mode.",

                "rows":
                    len(items)
            }

        if mode == "cloud":

            return {

                "success":
                    True,

                "queued":
                    True,

                "mode":
                    "cloud",

                "schedule_version":
                    version,

                "message":
                    "Weekly schedule queued for ESP8266. "
                    "It will sync automatically on the next poll.",

                "rows":
                    len(items)
            }

        self.refresh()

        url = (
            self.base_url()
            + "/schedule"
        )

        payload = {

            "items":
                items,

            "trigger_mode":
                "END_TIME_ONLY"
        }

        if version is not None:
            payload["version"] = int(version)

        response = requests.post(
            url,
            json=payload,
            timeout=self.timeout
        )

        if not response.ok:

            raise RuntimeError(
                f"ESP32 returned HTTP "
                f"{response.status_code}: "
                f"{response.text[:160]}"
            )

        try:

            result = response.json()
            result.setdefault("queued", False)
            result.setdefault("mode", "lan")
            return result

        except Exception:

            return {

                "success":
                    True,

                "queued":
                    False,

                "mode":
                    "lan",

                "message":
                    "Weekly schedule sent to ESP8266.",

                "rows":
                    len(items)
            }

    def test_bell(self):

        mode = get_connection_mode()

        if bool_setting(
            get_setting(
                "mock_mode",
                "false"
            )
        ):

            return {

                "success":
                    True,

                "queued":
                    False,

                "mode":
                    mode,

                "message":
                    "Mock bell test completed."
            }

        if mode == "cloud":

            cmd_id = queue_device_command("bell_test", {"duration_ms": 5000})

            return {

                "success":
                    True,

                "queued":
                    True,

                "mode":
                    "cloud",

                "command_id":
                    cmd_id,

                "message":
                    "Bell test queued for ESP8266. "
                    "It will ring for 5 seconds on the next poll."
            }

        self.refresh()

        response = requests.post(
            self.base_url()
            + "/bell/test",
            timeout=self.timeout
        )

        if not response.ok:

            raise RuntimeError(
                f"ESP32 returned HTTP "
                f"{response.status_code}"
            )

        try:

            result = response.json()
            result.setdefault("queued", False)
            result.setdefault("mode", "lan")
            return result

        except Exception:

            return {

                "success":
                    True,

                "queued":
                    False,

                "mode":
                    "lan",

                "message":
                    "Bell test completed."
            }

    def clear_schedule(self):

        mode = get_connection_mode()

        if bool_setting(
            get_setting(
                "mock_mode",
                "false"
            )
        ):

            return {

                "success":
                    True,

                "queued":
                    False,

                "mode":
                    mode,

                "message":
                    "Mock schedule clear completed."
            }

        if mode == "cloud":

            cmd_id = queue_device_command("clear_schedule", {})

            return {

                "success":
                    True,

                "queued":
                    True,

                "mode":
                    "cloud",

                "command_id":
                    cmd_id,

                "message":
                    "Clear-schedule command queued for ESP8266."
            }

        self.refresh()

        response = requests.post(
            self.base_url()
            + "/schedule/clear",
            timeout=self.timeout
        )

        if not response.ok:

            raise RuntimeError(
                f"ESP32 returned HTTP "
                f"{response.status_code}"
            )

        try:

            return response.json()

        except Exception:

            return {

                "success":
                    True,

                "message":
                    "ESP8266 schedule cleared."
            }

    def get_time(self):

        mode = get_connection_mode()

        if bool_setting(
            get_setting(
                "mock_mode",
                "false"
            )
        ):

            return {

                "time":
                    now_iso(),

                "mode":
                    mode,

                "mock":
                    True
            }

        if mode == "cloud":

            state = get_device_state()
            return {

                "time":
                    state.get("device_time"),

                "time_valid":
                    bool(state.get("time_valid")),

                "last_heartbeat":
                    state.get("last_heartbeat"),

                "mode":
                    "cloud"
            }

        self.refresh()

        response = requests.get(
            self.base_url()
            + "/time",
            timeout=self.timeout
        )

        if not response.ok:

            raise RuntimeError(
                f"ESP32 returned HTTP "
                f"{response.status_code}"
            )

        return response.json()


esp32 = ESP32Client()


# ============================================================================
# DATABASE SCHEDULE FUNCTIONS
# ============================================================================

def get_latest_schedule():

    conn = get_db()

    row = conn.execute(
        """
        SELECT *
        FROM schedules
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()

    conn.close()

    if row is None:

        return None

    try:

        items = json.loads(
            row["items_json"]
        )

    except Exception:

        items = []

    return {

        "id":
            row["id"],

        "version":
            row["version"],

        "source_filename":
            row["source_filename"],

        "items":
            items,

        "created_at":
            row["created_at"],

        "dispatched_at":
            row["dispatched_at"],

        "status":
            row["status"]
    }


def create_schedule(
    items,
    filename=None,
    dispatched=False,
    status_override=None
):

    with db_lock:

        conn = get_db()

        row = conn.execute(
            """
            SELECT MAX(version)
            AS max_version
            FROM schedules
            """
        ).fetchone()

        version = (
            row["max_version"] or 0
        ) + 1

        created = now_iso()

        dispatched_at = (
            created
            if dispatched
            else None
        )

        status = (
            status_override
            if status_override
            else (
                "active"
                if dispatched
                else "saved"
            )
        )

        if dispatched or status_override in ("pending_sync", "active"):

            conn.execute(
                """
                UPDATE schedules
                SET status = 'archived'
                WHERE status IN ('active', 'pending_sync')
                """
            )

        conn.execute(
            """
            INSERT INTO schedules
            (
                version,
                source_filename,
                items_json,
                created_at,
                dispatched_at,
                status
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                version,
                filename,
                json.dumps(
                    items
                ),
                created,
                dispatched_at,
                status
            )
        )

        conn.commit()

        conn.close()

    return get_latest_schedule()


# ============================================================================
# FRONTEND
# ============================================================================

@app.route("/login")
def login_page():
    if get_current_user() is not None:
        return redirect("/")
    login_path = os.path.join(FRONTEND_DIR, "login.html")
    if not os.path.exists(login_path):
        return "login.html not found in frontend folder.", 404
    return send_from_directory(FRONTEND_DIR, "login.html")


@app.route("/")
def index():

    index_path = os.path.join(
        FRONTEND_DIR,
        "index.html"
    )

    if not os.path.exists(
        index_path
    ):

        return """
        <h1>ChronoForge Backend Running</h1>
        <p>index.html was not found.</p>
        <p>Put index.html inside the frontend folder.</p>
        """, 404

    return send_from_directory(
        FRONTEND_DIR,
        "index.html"
    )


# ============================================================================
# AUTH & USER MANAGEMENT
# ============================================================================

@app.route("/api/auth/status", methods=["GET"])
def auth_status():
    user = get_current_user()
    return jsonify({
        "success": True,
        "data": {
            "authenticated": user is not None,
            "setup_required": not manager_exists(),
            "user": user
        }
    })


@app.route("/api/auth/setup", methods=["POST"])
def auth_setup_manager():
    if manager_exists():
        return jsonify({
            "success": False,
            "message": "Manager account already exists. Please sign in."
        }), 403

    body = request.get_json(silent=True) or {}
    username = str(body.get("username", "")).strip().lower()
    full_name = str(body.get("full_name", "")).strip()[:80] or "Manager"
    password = str(body.get("password", ""))

    if not USERNAME_RE.match(username):
        return jsonify({
            "success": False,
            "message": "Username must be 3-32 characters (letters, numbers, ., _, -)."
        }), 400

    if len(password) < 6:
        return jsonify({
            "success": False,
            "message": "Password must be at least 6 characters."
        }), 400

    now = now_iso()
    with db_lock:
        conn = get_db()
        existing_mgr = conn.execute(
            "SELECT id FROM users WHERE role = 'manager' LIMIT 1"
        ).fetchone()
        if existing_mgr is not None:
            conn.close()
            return jsonify({
                "success": False,
                "message": "Manager account already exists."
            }), 403
        try:
            cursor = conn.execute(
                """
                INSERT INTO users
                (username, full_name, password_hash, role, is_active, created_at, created_by, last_login_at)
                VALUES (?, ?, ?, 'manager', 1, ?, 'setup', ?)
                """,
                (username, full_name, generate_password_hash(password), now, now)
            )
            user_id = cursor.lastrowid
            conn.commit()
        except sqlite3.IntegrityError:
            conn.close()
            return jsonify({
                "success": False,
                "message": "Username is already taken."
            }), 409
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        conn.close()

    session.clear()
    session.permanent = True
    session["user_id"] = user_id

    log_event("INFO", "Manager account created", f"Initial setup by {username}")

    return jsonify({
        "success": True,
        "message": "Manager account created successfully.",
        "data": {"user": serialize_user(row)}
    }), 201


@app.route("/api/auth/login", methods=["POST"])
def auth_login():
    body = request.get_json(silent=True) or {}
    username = str(body.get("username", "")).strip().lower()
    password = str(body.get("password", ""))

    if not username or not password:
        return jsonify({
            "success": False,
            "message": "Username and password are required."
        }), 400

    conn = get_db()
    row = conn.execute(
        "SELECT * FROM users WHERE username = ?",
        (username,)
    ).fetchone()
    conn.close()

    if row is None or not check_password_hash(row["password_hash"], password):
        return jsonify({
            "success": False,
            "message": "Invalid username or password."
        }), 401

    if not row["is_active"]:
        return jsonify({
            "success": False,
            "message": "This account has been disabled by the manager."
        }), 403

    now = now_iso()
    with db_lock:
        conn = get_db()
        conn.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (now, row["id"])
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
        conn.close()

    session.clear()
    session.permanent = True
    session["user_id"] = row["id"]

    log_event("INFO", "User signed in", f"{username} ({row['role']})")

    return jsonify({
        "success": True,
        "message": "Signed in successfully.",
        "data": {"user": serialize_user(updated)}
    })


@app.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    user = get_current_user()
    if user:
        log_event("INFO", "User signed out", f"{user['username']} ({user['role']})")
    session.clear()
    return jsonify({
        "success": True,
        "message": "Signed out."
    })


@app.route("/api/auth/change-password", methods=["POST"])
def auth_change_password():
    user = get_current_user()
    if user is None:
        return jsonify({"success": False, "message": "Authentication required."}), 401

    body = request.get_json(silent=True) or {}
    current_password = str(body.get("current_password", ""))
    new_password = str(body.get("new_password", ""))

    if len(new_password) < 6:
        return jsonify({
            "success": False,
            "message": "New password must be at least 6 characters."
        }), 400

    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    conn.close()

    if row is None or not check_password_hash(row["password_hash"], current_password):
        return jsonify({
            "success": False,
            "message": "Current password is incorrect."
        }), 400

    with db_lock:
        conn = get_db()
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (generate_password_hash(new_password), user["id"])
        )
        conn.commit()
        conn.close()

    log_event("INFO", "Password changed", f"{user['username']}")

    return jsonify({
        "success": True,
        "message": "Password updated successfully."
    })


@app.route("/api/users", methods=["GET"])
def list_users():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT *
        FROM users
        ORDER BY CASE WHEN role = 'manager' THEN 0 ELSE 1 END, id ASC
        """
    ).fetchall()
    conn.close()
    return jsonify({
        "success": True,
        "data": {"users": [serialize_user(r) for r in rows]}
    })


@app.route("/api/users", methods=["POST"])
def create_user():
    manager = get_current_user()
    body = request.get_json(silent=True) or {}

    username = str(body.get("username", "")).strip().lower()
    full_name = str(body.get("full_name", "")).strip()[:80] or username
    password = str(body.get("password", ""))

    if not USERNAME_RE.match(username):
        return jsonify({
            "success": False,
            "message": "Username must be 3-32 characters (letters, numbers, ., _, -)."
        }), 400

    if len(password) < 6:
        return jsonify({
            "success": False,
            "message": "Password must be at least 6 characters."
        }), 400

    # Enforce single manager rule — manager can only add standard users
    now = now_iso()
    with db_lock:
        conn = get_db()
        try:
            cursor = conn.execute(
                """
                INSERT INTO users
                (username, full_name, password_hash, role, is_active, created_at, created_by)
                VALUES (?, ?, ?, 'user', 1, ?, ?)
                """,
                (
                    username,
                    full_name,
                    generate_password_hash(password),
                    now,
                    manager["username"] if manager else "manager"
                )
            )
            new_id = cursor.lastrowid
            conn.commit()
        except sqlite3.IntegrityError:
            conn.close()
            return jsonify({
                "success": False,
                "message": "That username already exists."
            }), 409
        row = conn.execute("SELECT * FROM users WHERE id = ?", (new_id,)).fetchone()
        conn.close()

    log_event(
        "INFO",
        "User account added",
        f"{username} added by {manager['username'] if manager else 'manager'}"
    )

    return jsonify({
        "success": True,
        "message": f"User '{username}' created.",
        "data": {"user": serialize_user(row)}
    }), 201


@app.route("/api/users/<int:user_id>", methods=["PATCH"])
def update_user(user_id):
    conn = get_db()
    target = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()

    if target is None:
        return jsonify({"success": False, "message": "User not found."}), 404

    body = request.get_json(silent=True) or {}
    updates = []
    params = []

    if "full_name" in body:
        name = str(body["full_name"]).strip()[:80]
        if name:
            updates.append("full_name = ?")
            params.append(name)

    if "is_active" in body:
        active_val = 1 if bool(body["is_active"]) else 0
        if target["role"] == "manager" and active_val == 0:
            return jsonify({
                "success": False,
                "message": "The manager account cannot be disabled."
            }), 400
        updates.append("is_active = ?")
        params.append(active_val)

    if "password" in body and str(body["password"]):
        new_pw = str(body["password"])
        if len(new_pw) < 6:
            return jsonify({
                "success": False,
                "message": "Password must be at least 6 characters."
            }), 400
        updates.append("password_hash = ?")
        params.append(generate_password_hash(new_pw))

    if not updates:
        return jsonify({"success": False, "message": "No valid changes provided."}), 400

    params.append(user_id)
    with db_lock:
        conn = get_db()
        conn.execute(
            f"UPDATE users SET {', '.join(updates)} WHERE id = ?",
            tuple(params)
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        conn.close()

    log_event("INFO", "User account updated", f"{target['username']}")

    return jsonify({
        "success": True,
        "message": f"User '{target['username']}' updated.",
        "data": {"user": serialize_user(updated)}
    })


@app.route("/api/users/<int:user_id>", methods=["DELETE"])
def delete_user(user_id):
    conn = get_db()
    target = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()

    if target is None:
        return jsonify({"success": False, "message": "User not found."}), 404

    if target["role"] == "manager":
        return jsonify({
            "success": False,
            "message": "The manager account cannot be deleted."
        }), 400

    with db_lock:
        conn = get_db()
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.commit()
        conn.close()

    log_event("INFO", "User account deleted", f"{target['username']}")

    return jsonify({
        "success": True,
        "message": f"User '{target['username']}' deleted."
    })


@app.route(
    "/<path:path>"
)
def frontend_files(
    path
):

    requested = os.path.join(
        FRONTEND_DIR,
        path
    )

    if os.path.isfile(
        requested
    ):

        return send_from_directory(
            FRONTEND_DIR,
            path
        )

    return jsonify({

        "success":
            False,

        "message":
            "Frontend file not found."
    }), 404


# ============================================================================
# HEALTH
# ============================================================================

@app.route(
    "/api/health"
)
def health():

    return jsonify({

        "success":
            True,

        "message":
            "ChronoForge backend is running.",

        "time":
            now_iso()
    })


# ============================================================================
# STATUS
# ============================================================================

@app.route(
    "/api/status"
)
def status():

    latest = get_latest_schedule()

    esp_status = esp32.status()

    schedule_rows = 0

    if latest:

        schedule_rows = len(
            latest["items"]
        )

    return jsonify({

        "success":
            True,

        "data": {

            "esp32":
                esp_status,

            "connection_mode":
                get_connection_mode(),

            "is_cloud_host":
                IS_CLOUD_HOST,

            "mock_mode":
                bool_setting(
                    get_setting(
                        "mock_mode",
                        "false"
                    )
                ),

            "schedule": {

                "loaded":
                    latest is not None,

                "version":
                    latest["version"]
                    if latest
                    else None,

                "status":
                    latest["status"]
                    if latest
                    else None,

                "rows":
                    schedule_rows,

                "expected_rows":
                    41,

                "dispatched_at":
                    latest["dispatched_at"]
                    if latest
                    else None
            }
        }
    })


# ============================================================================
# ESP8266 CLOUD POLLING ENDPOINTS (authenticated with X-Device-Key)
# ============================================================================

@app.route(
    "/api/device/heartbeat",
    methods=["POST"]
)
def device_heartbeat():

    if not require_device_auth():

        return jsonify({
            "success": False,
            "message": "Unauthorized device key."
        }), 401

    body = request.get_json(silent=True) or {}

    ip_val = str(body.get("ip", "")).strip() or request.remote_addr or ""
    firmware_val = str(body.get("firmware", "ChronoForge ESP8266")).strip()[:64]
    wifi_val = str(body.get("wifi", "connected")).strip()[:24]
    rssi_val = body.get("rssi")
    try:
        rssi_val = int(rssi_val) if rssi_val is not None else None
    except Exception:
        rssi_val = None
    bell_active = 1 if body.get("bell_active") else 0
    time_valid = 1 if body.get("time_valid") else 0
    device_time = str(body.get("time", "")).strip()[:40]
    try:
        sched_count = int(body.get("schedule_count", 0))
    except Exception:
        sched_count = 0
    try:
        sched_version = int(body.get("schedule_version", 0))
    except Exception:
        sched_version = 0

    now = now_iso()

    with db_lock:
        conn = get_db()
        conn.execute(
            """
            UPDATE device_state
            SET connected_ip = ?,
                firmware = ?,
                wifi_status = ?,
                rssi = ?,
                bell_active = ?,
                time_valid = ?,
                device_time = ?,
                schedule_count = ?,
                schedule_version = ?,
                last_heartbeat = ?
            WHERE id = 1
            """,
            (
                ip_val,
                firmware_val,
                wifi_val,
                rssi_val,
                bell_active,
                time_valid,
                device_time,
                sched_count,
                sched_version,
                now
            )
        )
        conn.commit()
        conn.close()

    return jsonify({
        "success": True,
        "server_time": now
    })


@app.route(
    "/api/device/sync",
    methods=["GET"]
)
def device_sync():

    if not require_device_auth():

        return jsonify({
            "success": False,
            "message": "Unauthorized device key."
        }), 401

    try:
        device_version = int(request.args.get("version", "0"))
    except Exception:
        device_version = 0

    now = now_iso()

    with db_lock:
        conn = get_db()
        conn.execute(
            """
            UPDATE device_state
            SET last_heartbeat = ?,
                last_sync = ?,
                schedule_version = ?
            WHERE id = 1
            """,
            (now, now, device_version)
        )
        conn.commit()
        conn.close()

    # Look for the latest schedule queued for device sync or active
    conn = get_db()
    row = conn.execute(
        """
        SELECT *
        FROM schedules
        WHERE status IN ('pending_sync', 'active', 'dispatched')
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    conn.close()

    latest_version = row["version"] if row else 0
    # Always deliver a schedule in 'pending_sync' regardless of version number
    # (prevents stuck schedules after Render free-tier DB resets!)
    needs_update = bool(row and row["status"] == "pending_sync")

    # Also allow catching up a newly flashed device whose version is 0
    if row and device_version == 0 and row["status"] in ("active", "dispatched", "pending_sync"):
        needs_update = True

    compact = str(request.args.get("compact", "")).strip().lower() in ("1", "true", "yes")

    response_payload = {
        "success": True,
        "server_time": now,
        "schedule_version": latest_version,
        "needs_schedule_update": needs_update,
        "trigger_mode": "END_TIME_ONLY",
        "pending_command": get_next_pending_command()
    }

    if needs_update and row:
        try:
            all_items = json.loads(row["items_json"])
        except Exception:
            all_items = []
            response_payload["needs_schedule_update"] = False

        if compact:
            # Tiny ~220-byte response: ESP8266 fetches each day separately (~650 bytes/req)
            # to avoid BearSSL/heap exhaustion on ESP8266!
            days_present = []
            for item in all_items:
                d = str(item.get("day", "")).strip().upper()
                if d and d not in days_present:
                    days_present.append(d)
            response_payload["total_items"] = len(all_items)
            response_payload["days"] = days_present
        else:
            response_payload["items"] = all_items

    return jsonify(response_payload)


@app.route(
    "/api/device/schedule/day/<day_name>",
    methods=["GET"]
)
def device_schedule_by_day(day_name):

    if not require_device_auth():

        return jsonify({
            "success": False,
            "message": "Unauthorized device key."
        }), 401

    target_day = str(day_name or "").strip().upper()
    if target_day not in DAY_NAMES:
        return jsonify({
            "success": False,
            "message": "Invalid day name."
        }), 400

    conn = get_db()
    row = conn.execute(
        """
        SELECT *
        FROM schedules
        WHERE status IN ('pending_sync', 'active', 'dispatched')
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    conn.close()

    if row is None:
        return jsonify({
            "success": True,
            "schedule_version": 0,
            "day": target_day,
            "items": []
        })

    try:
        all_items = json.loads(row["items_json"])
    except Exception:
        all_items = []

    day_items = [
        item for item in all_items
        if str(item.get("day", "")).strip().upper() == target_day
    ]

    return jsonify({
        "success": True,
        "schedule_version": row["version"],
        "day": target_day,
        "items": day_items
    })


@app.route(
    "/api/device/ack",
    methods=["POST"]
)
def device_ack():

    if not require_device_auth():

        return jsonify({
            "success": False,
            "message": "Unauthorized device key."
        }), 401

    body = request.get_json(silent=True) or {}
    now = now_iso()

    acked_version = body.get("schedule_version")
    cmd_id = body.get("command_id")
    message = str(body.get("message", "acknowledged")).strip()[:200]
    success = bool(body.get("success", True))

    if acked_version is not None:
        try:
            ver_int = int(acked_version)
            if success and ver_int > 0:
                mark_schedule_dispatched(ver_int)
                with db_lock:
                    conn = get_db()
                    conn.execute(
                        """
                        UPDATE device_state
                        SET schedule_version = ?,
                            schedule_count = ?,
                            last_sync = ?,
                            last_heartbeat = ?
                        WHERE id = 1
                        """,
                        (
                            ver_int,
                            int(body.get("schedule_count", 0)),
                            now,
                            now
                        )
                    )
                    conn.commit()
                    conn.close()
                log_event(
                    "INFO",
                    "ESP8266 confirmed schedule sync",
                    f"Version v{ver_int}: {message}"
                )
            elif not success:
                log_event(
                    "ERROR",
                    "ESP8266 schedule sync failed",
                    f"Version v{ver_int}: {message}"
                )
        except Exception:
            pass

    if cmd_id is not None:
        try:
            mark_command_acked(int(cmd_id), message)
            log_event(
                "INFO" if success else "ERROR",
                "ESP8266 command completed",
                f"Command #{cmd_id}: {message}"
            )
        except Exception:
            pass

    return jsonify({
        "success": True,
        "server_time": now
    })


@app.route(
    "/api/esp32/time",
    methods=["GET"]
)
def esp32_time():
    try:
        data = esp32.get_time()
        return jsonify({
            "success": True,
            "data": data
        })
    except Exception as error:
        return jsonify({
            "success": False,
            "message": f"Could not fetch ESP8266 time: {error}"
        }), 502


@app.route(
    "/api/schedule/clear",
    methods=["POST"]
)
def clear_esp_schedule():
    try:
        result = esp32.clear_schedule()
        log_event(
            "INFO",
            "Schedule clear requested",
            result.get("message", "Clear schedule sent to ESP8266.")
        )
        return jsonify({
            "success": True,
            "message": result.get("message", "Schedule clear requested."),
            "data": result
        })
    except Exception as error:
        log_event(
            "ERROR",
            "Schedule clear failed",
            str(error)
        )
        return jsonify({
            "success": False,
            "message": f"Could not clear ESP8266 schedule: {error}"
        }), 502


# ============================================================================
# GET CURRENT SCHEDULE
# ============================================================================

@app.route(
    "/api/schedule",
    methods=["GET"]
)
def get_schedule():

    schedule = get_latest_schedule()

    return jsonify({

        "success":
            True,

        "data": {

            "schedule":
                schedule
        }
    })


# ============================================================================
# VALIDATE
# ============================================================================

@app.route(
    "/api/schedule/validate",
    methods=["POST"]
)
def validate_schedule():

    data = request.get_json(
        silent=True
    ) or {}

    items = data.get(
        "items",
        []
    )

    # ------------------------------------------------------------------------
    # RESTORE MISSING DAYS BEFORE VALIDATION
    # ------------------------------------------------------------------------

    original_count = (
        len(items)
        if isinstance(items, list)
        else 0
    )

    restored_items, restored = restore_missing_days(
        items
    )

    # If exactly 41 rows, enforce complete standard structure.
    if (
        isinstance(
            restored_items,
            list
        )
        and len(restored_items) == 41
    ):

        restored_items = enforce_standard_41_row_structure(
            restored_items
        )

    errors = validate_schedule_items(
        restored_items
    )

    if errors:

        log_event(
            "WARN",
            "Weekly schedule validation failed",
            f"{len(errors)} error(s)"
        )

    else:

        log_event(
            "INFO",
            "Weekly schedule validated",
            f"{len(restored_items)} row(s)"
        )

    return jsonify({

        "success":
            True,

        "data": {

            "valid":
                len(errors) == 0,

            "errors":
                errors,

            "expected_rows":
                41,

            "received_rows":
                original_count,

            "restored_missing_days":
                restored,

            "items":
                restored_items
        }
    })


# ============================================================================
# SAVE SCHEDULE
# ============================================================================

@app.route(
    "/api/schedule",
    methods=["POST"]
)
def save_schedule():

    data = request.get_json(
        silent=True
    ) or {}

    items = data.get(
        "items",
        []
    )

    filename = data.get(
        "filename"
    )

    # ------------------------------------------------------------------------
    # FIX MISSING DAYS BEFORE VALIDATION
    # ------------------------------------------------------------------------

    items, restored = restore_missing_days(
        items
    )

    if (
        isinstance(items, list)
        and len(items) == 41
    ):

        items = enforce_standard_41_row_structure(
            items
        )

    errors = validate_schedule_items(
        items
    )

    if errors:

        return jsonify({

            "success":
                False,

            "message":
                "Weekly schedule validation failed.",

            "data": {

                "errors":
                    errors
            }
        }), 400

    cleaned = clean_schedule_items(
        items
    )

    # ------------------------------------------------------------------------
    # FINAL 41 ROW SAFETY CHECK
    # ------------------------------------------------------------------------

    if len(cleaned) != 41:

        return jsonify({

            "success":
                False,

            "message":
                "Weekly schedule must contain exactly "
                "41 bell rows after safety filtering.",

            "data": {

                "rows":
                    len(cleaned),

                "expected_rows":
                    41
            }
        }), 400

    schedule = create_schedule(
        cleaned,
        filename,
        dispatched=False
    )

    log_event(
        "INFO",
        "Weekly schedule saved",
        f"Version {schedule['version']}, "
        f"{len(cleaned)} rows"
    )

    return jsonify({

        "success":
            True,

        "message":
            f"Weekly schedule saved as version "
            f"{schedule['version']}.",

        "data": {

            "schedule":
                schedule,

            "restored_missing_days":
                restored
        }
    })


# ============================================================================
# HISTORY
# ============================================================================

@app.route(
    "/api/schedules",
    methods=["GET"]
)
def schedules():

    conn = get_db()

    rows = conn.execute(
        """
        SELECT *
        FROM schedules
        ORDER BY id DESC
        """
    ).fetchall()

    conn.close()

    result = []

    for row in rows:

        try:

            item_count = len(
                json.loads(
                    row["items_json"]
                )
            )

        except Exception:

            item_count = 0

        result.append({

            "id":
                row["id"],

            "version":
                row["version"],

            "source_filename":
                row["source_filename"],

            "created_at":
                row["created_at"],

            "dispatched_at":
                row["dispatched_at"],

            "status":
                row["status"],

            "rows":
                item_count
        })

    return jsonify({

        "success":
            True,

        "data": {

            "schedules":
                result
        }
    })


# ============================================================================
# PDF UPLOAD
# ============================================================================

@app.route(
    "/api/upload",
    methods=["POST"]
)
def upload():

    if "file" not in request.files:

        return jsonify({

            "success":
                False,

            "message":
                "No PDF file uploaded."
        }), 400

    file = request.files["file"]

    if not file.filename:

        return jsonify({

            "success":
                False,

            "message":
                "No file selected."
        }), 400

    filename = file.filename

    if not filename.lower().endswith(
        ".pdf"
    ):

        return jsonify({

            "success":
                False,

            "message":
                "Only PDF files are supported."
        }), 400

    safe_name = re.sub(
        r"[^A-Za-z0-9_.-]",
        "_",
        filename
    )

    path = os.path.join(
        UPLOAD_DIR,
        safe_name
    )

    file.save(path)

    try:

        result = extract_timetable(
            path
        )

        items = result["items"]

        # --------------------------------------------------------------------
        # FINAL PDF SAFETY
        # --------------------------------------------------------------------

        if len(items) != 41:

            return jsonify({

                "success":
                    False,

                "message":
                    "Generated timetable does not contain "
                    "exactly 41 rows.",

                "data": {

                    "rows":
                        len(items),

                    "expected_rows":
                        41
                }
            }), 400

        # Make sure days are correct.

        items = enforce_standard_41_row_structure(
            items
        )

        log_event(
            "INFO",
            "Weekly timetable PDF uploaded",
            f"{safe_name}, "
            f"{len(items)} rows"
        )

        return jsonify({

            "success":
                True,

            "message":
                "Weekly timetable extracted successfully.",

            "data": {

                "items":
                    items,

                "warnings":
                    result.get(
                        "warnings",
                        []
                    ),

                "strategy_used":
                    result.get(
                        "strategy_used",
                        "unknown"
                    ),

                "detected_days":
                    result.get(
                        "detected_days",
                        []
                    ),

                "detected_periods":
                    result.get(
                        "detected_periods",
                        []
                    ),

                "detected_time_ranges":
                    result.get(
                        "detected_time_ranges",
                        []
                    ),

                "mapped_periods":
                    result.get(
                        "mapped_periods",
                        []
                    ),

                "weekly_summary":
                    result.get(
                        "weekly_summary",
                        {}
                    ),

                "saturday":
                    result.get(
                        "saturday",
                        {}
                    ),

                "sunday":
                    result.get(
                        "sunday",
                        {
                            "enabled":
                                False,

                            "status":
                                "NO BELLS"
                        }
                    ),

                "lunch_break":
                    result.get(
                        "lunch_break",
                        {}
                    )
            }
        })

    except Exception as error:

        log_event(
            "ERROR",
            "PDF extraction failed",
            str(error)
        )

        return jsonify({

            "success":
                False,

            "message":
                f"PDF extraction failed: {error}"
        }), 500


# ============================================================================
# SEND TO ESP32
# ============================================================================

@app.route(
    "/api/send-to-esp32",
    methods=["POST"]
)
def send_to_esp32():

    data = request.get_json(
        silent=True
    ) or {}

    items = data.get(
        "items",
        []
    )

    filename = data.get(
        "filename"
    )

    # ------------------------------------------------------------------------
    # MAIN FIX
    #
    # Restore missing day values before validation and ESP32 dispatch.
    # ------------------------------------------------------------------------

    items, restored = restore_missing_days(
        items
    )

    # Standard 41-row timetable gets exact day mapping.

    if (
        isinstance(items, list)
        and len(items) == 41
    ):

        items = enforce_standard_41_row_structure(
            items
        )

    errors = validate_schedule_items(
        items
    )

    if errors:

        return jsonify({

            "success":
                False,

            "message":
                "Weekly schedule validation failed.",

            "data": {

                "errors":
                    errors
            }
        }), 400

    cleaned = clean_schedule_items(
        items
    )

    # ------------------------------------------------------------------------
    # FINAL SAFETY FILTER
    # ------------------------------------------------------------------------

    cleaned = [

        item

        for item in cleaned

        if not (
            item["day"] == "SATURDAY"
            and (
                item["period"] == "7"
                or (
                    item["start"] == "16:00"
                    and item["end"] == "17:00"
                )
            )
        )
    ]

    # ------------------------------------------------------------------------
    # SUNDAY SAFETY
    # ------------------------------------------------------------------------

    cleaned = [

        item

        for item in cleaned

        if item["day"] != "SUNDAY"
    ]

    # ------------------------------------------------------------------------
    # LUNCH SAFETY
    # ------------------------------------------------------------------------

    cleaned = [

        item

        for item in cleaned

        if not (
            item["start"] == "12:00"
            and item["end"] == "13:00"
        )
    ]

    # ------------------------------------------------------------------------
    # EXACT 41 ROW CHECK
    # ------------------------------------------------------------------------

    if len(cleaned) != 41:

        return jsonify({

            "success":
                False,

            "message":
                "Safety validation stopped the schedule because "
                "the final weekly timetable does not contain "
                "exactly 41 bell rows.",

            "data": {

                "rows_sent":
                    len(cleaned),

                "expected_rows":
                    41
            }
        }), 400

    try:

        mode = get_connection_mode()
        is_mock = bool_setting(get_setting("mock_mode", "false"))

        if mode == "cloud" and not is_mock:

            schedule = create_schedule(
                cleaned,
                filename,
                dispatched=False,
                status_override="pending_sync"
            )

            esp_result = esp32.send_schedule(
                cleaned,
                version=schedule["version"]
            )

            log_event(
                "INFO",
                "Weekly schedule queued for ESP8266 cloud sync",
                f"Version {schedule['version']}, "
                f"{len(cleaned)} rows"
            )

            dispatch_message = esp_result.get(
                "message",
                f"Weekly schedule v{schedule['version']} queued for ESP8266 cloud sync."
            )

        else:

            esp_result = esp32.send_schedule(
                cleaned
            )

            schedule = create_schedule(
                cleaned,
                filename,
                dispatched=True
            )

            log_event(
                "INFO",
                "Weekly schedule dispatched to ESP8266",
                f"Version {schedule['version']}, "
                f"{len(cleaned)} rows"
            )

            dispatch_message = esp_result.get(
                "message",
                "Weekly schedule dispatched to ESP8266 successfully."
            )

        return jsonify({

            "success":
                True,

            "message":
                dispatch_message,

            "data": {

                "schedule":
                    schedule,

                "esp32":
                    esp_result,

                "connection_mode":
                    mode,

                "rows_sent":
                    len(cleaned),

                "expected_rows":
                    41,

                "restored_missing_days":
                    restored,

                "trigger_mode":
                    "END_TIME_ONLY"
            }
        })

    except Exception as error:

        log_event(
            "ERROR",
            "ESP32 weekly schedule dispatch failed",
            str(error)
        )

        return jsonify({

            "success":
                False,

            "message":
                f"Could not send schedule to ESP32: {error}"
        }), 502


# ============================================================================
# BELL TEST
# ============================================================================

@app.route(
    "/api/bell/test",
    methods=["POST"]
)
def bell_test():

    try:

        result = esp32.test_bell()

        log_event(
            "INFO",
            "Manual bell test",
            "Relay test requested."
        )

        return jsonify({

            "success":
                True,

            "message":
                result.get(
                    "message",
                    "Bell test completed."
                ),

            "data":
                result
        })

    except Exception as error:

        log_event(
            "ERROR",
            "Manual bell test failed",
            str(error)
        )

        return jsonify({

            "success":
                False,

            "message":
                f"Bell test failed: {error}"
        }), 502


# ============================================================================
# LOGS
# ============================================================================

@app.route(
    "/api/logs",
    methods=["GET"]
)
def logs():

    try:

        limit = int(
            request.args.get(
                "limit",
                "150"
            )
        )

    except Exception:

        limit = 150

    limit = max(
        1,
        min(
            limit,
            500
        )
    )

    conn = get_db()

    rows = conn.execute(
        """
        SELECT *
        FROM logs
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,)
    ).fetchall()

    conn.close()

    result = []

    for row in rows:

        result.append({

            "id":
                row["id"],

            "timestamp":
                row["timestamp"],

            "level":
                row["level"],

            "event":
                row["event"],

            "details":
                row["details"]
        })

    return jsonify({

        "success":
            True,

        "data": {

            "logs":
                result
        }
    })


# ============================================================================
# SETTINGS GET
# ============================================================================

@app.route(
    "/api/settings",
    methods=["GET"]
)
def get_settings():

    env_key_set = bool(os.environ.get("DEVICE_API_KEY", "").strip())

    settings = {

        "connection_mode":
            get_connection_mode(),

        "is_cloud_host":
            IS_CLOUD_HOST,

        "device_api_key":
            get_effective_device_api_key(),

        "device_api_key_from_env":
            env_key_set,

        "device_online_window_seconds":
            get_setting(
                "device_online_window_seconds",
                "90"
            ),

        "esp32_host":
            get_setting(
                "esp32_host",
                ""
            ),

        "esp32_port":
            get_setting(
                "esp32_port",
                "80"
            ),

        "esp32_timeout_seconds":
            get_setting(
                "esp32_timeout_seconds",
                "3"
            ),

        "bell_test_duration_seconds":
            get_setting(
                "bell_test_duration_seconds",
                "5"
            ),

        "mock_mode":
            get_setting(
                "mock_mode",
                "false"
            )
    }

    return jsonify({

        "success":
            True,

        "data": {

            "settings":
                settings
        }
    })


# ============================================================================
# SETTINGS POST
# ============================================================================

@app.route(
    "/api/settings",
    methods=["POST"]
)
def save_settings():

    data = request.get_json(
        silent=True
    ) or {}

    if "connection_mode" in data:
        mode = str(data["connection_mode"]).strip().lower()
        if IS_CLOUD_HOST and mode == "lan":
            return jsonify({
                "success": False,
                "message": "Direct LAN mode is not available on Render because cloud servers cannot reach private Wi-Fi IPs (192.168.x.x). Keep Cloud Polling enabled."
            }), 400
        if mode in ("cloud", "lan"):
            set_setting("connection_mode", mode)

    if data.get("regenerate_device_key") and not os.environ.get("DEVICE_API_KEY", "").strip():
        set_setting("device_api_key", secrets.token_urlsafe(18))
    elif "device_api_key" in data and not os.environ.get("DEVICE_API_KEY", "").strip():
        key_val = str(data["device_api_key"]).strip()
        if key_val:
            set_setting("device_api_key", key_val)

    if "device_online_window_seconds" in data:
        set_setting(
            "device_online_window_seconds",
            str(data["device_online_window_seconds"]).strip()
        )

    if "esp32_host" in data:

        set_setting(
            "esp32_host",
            str(
                data["esp32_host"]
            ).strip()
        )

    if "esp32_port" in data:

        set_setting(
            "esp32_port",
            str(
                data["esp32_port"]
            ).strip()
        )

    if "esp32_timeout_seconds" in data:

        set_setting(
            "esp32_timeout_seconds",
            str(
                data[
                    "esp32_timeout_seconds"
                ]
            )
        )

    if "bell_test_duration_seconds" in data:

        set_setting(
            "bell_test_duration_seconds",
            str(
                data[
                    "bell_test_duration_seconds"
                ]
            )
        )

    if "mock_mode" in data:

        set_setting(
            "mock_mode",
            "true"
            if bool(
                data["mock_mode"]
            )
            else "false"
        )

    log_event(
        "INFO",
        "Settings updated",
        "ESP32 connection settings changed."
    )

    return jsonify({

        "success":
            True,

        "message":
            "Settings saved successfully."
    })


# ============================================================================
# ERROR HANDLERS
# ============================================================================

@app.errorhandler(404)
def not_found(error):

    if request.path.startswith(
        "/api/"
    ):

        return jsonify({

            "success":
                False,

            "message":
                "API endpoint not found."
        }), 404

    return error


@app.errorhandler(413)
def too_large(error):

    return jsonify({

        "success":
            False,

        "message":
            "File too large. "
            "Maximum size is 15 MB."
    }), 413


# ============================================================================
# RUN
# ============================================================================

if __name__ == "__main__":

    print()
    print("=" * 70)
    print(
        "CHRONOFORGE — "
        "SMART INSTITUTIONAL BELL SYSTEM"
    )
    print("=" * 70)
    print()

    print(
        "Frontend :",
        FRONTEND_DIR
    )

    print(
        "Database :",
        DB_PATH
    )

    print()

    print(
        "Website  : "
        "http://127.0.0.1:5000"
    )

    print(
        "Health   : "
        "http://127.0.0.1:5000/api/health"
    )

    print()

    print(
        "PDF      : "
        "Weekly timetable recognition"
    )

    print()

    print(
        "Monday   : 7 periods "
        "(09:00 AM - 05:00 PM)"
    )

    print(
        "Tuesday  : 7 periods "
        "(09:00 AM - 05:00 PM)"
    )

    print(
        "Wednesday: 7 periods "
        "(09:00 AM - 05:00 PM)"
    )

    print(
        "Thursday : 7 periods "
        "(09:00 AM - 05:00 PM)"
    )

    print(
        "Friday   : 7 periods "
        "(09:00 AM - 05:00 PM)"
    )

    print(
        "Saturday : 6 periods "
        "(09:00 AM - 04:00 PM)"
    )

    print(
        "Sunday   : NO BELLS"
    )

    print()

    print(
        "Lunch    : "
        "12:00 PM - 01:00 PM"
    )

    print(
        "Saturday 04:00 PM - 05:00 PM : REMOVED"
    )

    print()

    print(
        "Total    : 41 weekly bell rows"
    )

    print(
        "Monday-Friday periods : 7/day"
    )

    print(
        "Saturday periods      : 6"
    )

    print(
        "Sunday                 : NO BELLS"
    )

    print()

    print(
        "Mode     : END TIME ONLY"
    )

    print(
        "Frontend : 12-hour display"
    )

    print(
        "Backend  : 24-hour internal"
    )

    print()

    print(
        "ESP32 double-bell logic : PRESERVED"
    )

    print()

    print("=" * 70)
    print()

    port = int(os.environ.get("PORT", "5000"))
    debug = bool_setting(os.environ.get("FLASK_DEBUG", "false"))

    app.run(
        host="0.0.0.0",
        port=port,
        debug=debug
    )