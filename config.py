"""
Central configuration for the Barangay Evacuation Monitoring System.
"""

import os
import json

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_env_file(path):
    """Load simple KEY=VALUE lines from a local .env file.

    Real environment variables always win, so an operator can override any
    setting without editing the file.
    """
    if not os.path.isfile(path):
        return

    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


_load_env_file(os.path.join(BASE_DIR, ".env"))

# ----------------------------------------------------------------------------
# PATHS
# ----------------------------------------------------------------------------

UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
RESIDENT_PHOTO_FOLDER = os.path.join(UPLOAD_FOLDER, "residents")
SNAPSHOT_FOLDER = os.path.join(UPLOAD_FOLDER, "snapshots")

# Check-in evidence photos are optional. Keep this disabled unless the
# installation specifically needs a photo for every face check-in.
SAVE_CHECKIN_SNAPSHOTS = os.environ.get("SAVE_CHECKIN_SNAPSHOTS", "0") == "1"

for _folder in (UPLOAD_FOLDER, RESIDENT_PHOTO_FOLDER, SNAPSHOT_FOLDER):
    os.makedirs(_folder, exist_ok=True)


# ----------------------------------------------------------------------------
# DATABASE (XAMPP / MariaDB)
# ----------------------------------------------------------------------------

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", "3306")),
    "user": os.environ.get("DB_USER", "root"),
    "password": os.environ.get("DB_PASS", ""),
    "database": os.environ.get("DB_NAME", "barangay_evacuation"),
    "charset": "utf8mb4",
    "use_unicode": True,
    "autocommit": False,
}

DB_CONFIG_SERVER = {
    "host": DB_CONFIG["host"],
    "port": DB_CONFIG["port"],
    "user": DB_CONFIG["user"],
    "password": DB_CONFIG["password"],
    "charset": "utf8mb4",
    "use_unicode": True,
    "autocommit": True,
}

DB_POOL_SIZE = 8
DB_POOL_NAME = "evacuation_pool"


# ----------------------------------------------------------------------------
# FLASK
# ----------------------------------------------------------------------------

APP_HOST = os.environ.get("HOST", "127.0.0.1")
APP_PORT = int(os.environ.get("PORT", "5001"))
APP_DEBUG = os.environ.get("FLASK_DEBUG", "0") == "1"

# Set TRUST_PROXY=1 only when a reverse proxy (Caddy/Nginx/Cloudflare) is in
# front and passes X-Forwarded-Proto/Host.  This keeps Flask-generated URLs on
# HTTPS instead of falling back to HTTP.
TRUST_PROXY = os.environ.get("TRUST_PROXY", "0") == "1"

# Keep this false on plain HTTP/localhost. Set it to 1 only when the app is
# served through HTTPS (for example, behind a reverse proxy).
SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
PERMANENT_SESSION_LIFETIME_DAYS = int(os.environ.get("SESSION_LIFETIME_DAYS", "7"))

# Waitress is the production WSGI server. Threads should stay modest because
# face recognition and camera work are CPU-heavy.
WAITRESS_THREADS = int(os.environ.get("WAITRESS_THREADS", "8"))

# Simple in-process login throttling. Five failures lock that username/IP pair
# for five minutes. Configure only if the deployment needs different limits.
LOGIN_MAX_ATTEMPTS = int(os.environ.get("LOGIN_MAX_ATTEMPTS", "5"))
LOGIN_WINDOW_SECONDS = int(os.environ.get("LOGIN_WINDOW_SECONDS", "300"))
LOGIN_LOCKOUT_SECONDS = int(os.environ.get("LOGIN_LOCKOUT_SECONDS", "300"))

_secret_file = os.path.join(BASE_DIR, ".secret_key")
if os.path.exists(_secret_file):
    with open(_secret_file, "r", encoding="utf-8") as _f:
        SECRET_KEY = _f.read().strip()
else:
    import secrets

    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    with open(_secret_file, "w", encoding="utf-8") as _f:
        _f.write(SECRET_KEY)


# ----------------------------------------------------------------------------
# CAMERA
# ----------------------------------------------------------------------------

CAMERA_INDEX = int(os.environ.get("CAMERA_INDEX", "0"))
CAMERA_FALLBACK_INDEX = int(os.environ.get("CAMERA_FALLBACK_INDEX", "1"))
CAMERA_WIDTH = int(os.environ.get("CAMERA_WIDTH", "640"))
CAMERA_HEIGHT = int(os.environ.get("CAMERA_HEIGHT", "480"))
CAMERA_MIRROR = os.environ.get("CAMERA_MIRROR", "1") == "1"
CAMERA_WARMUP_FRAMES = 5
# DirectShow opens much faster than the default MSMF backend on Windows.
# Set CAMERA_BACKEND=any to let OpenCV decide, or msmf/v4l2 to force one.
CAMERA_BACKEND = os.environ.get("CAMERA_BACKEND", "dshow" if os.name == "nt" else "any").strip().lower()

# Multi-barangay camera mapping: JSON like {"1": 0, "2": 1} (barangay_id: camera_index)
CAMERA_BARANGAY_MAP_RAW = os.environ.get("CAMERA_BARANGAY_MAP", "")
try:
    CAMERA_BARANGAY_MAP = json.loads(CAMERA_BARANGAY_MAP_RAW) if CAMERA_BARANGAY_MAP_RAW else {}
except Exception:
    CAMERA_BARANGAY_MAP = {}
CAMERA_DEFAULT_INDEX = int(os.environ.get("CAMERA_DEFAULT_INDEX", "0"))

# Online users capture frames with their own browser camera.  The browser
# picker uses device IDs/names, not OpenCV's numeric indices.
BROWSER_CAMERA_MAX_FRAME_BYTES = int(
    os.environ.get("BROWSER_CAMERA_MAX_FRAME_BYTES", str(2 * 1024 * 1024))
)
BROWSER_CAMERA_IDLE_SECONDS = int(
    os.environ.get("BROWSER_CAMERA_IDLE_SECONDS", "300")
)
BROWSER_CAMERA_CAPTURE_MS = int(
    os.environ.get("BROWSER_CAMERA_CAPTURE_MS", "700")
)


# ----------------------------------------------------------------------------
# FACE RECOGNITION
# ----------------------------------------------------------------------------

MODEL_FOLDER = os.path.join(BASE_DIR, "models")
YUNET_MODEL = os.environ.get(
    "YUNET_MODEL", os.path.join(MODEL_FOLDER, "face_detection_yunet_2023mar.onnx")
)
SFACE_MODEL = os.environ.get(
    "SFACE_MODEL", os.path.join(MODEL_FOLDER, "face_recognition_sface_2021dec.onnx")
)
MODEL_DOWNLOAD_URLS = {
    "face_detection_yunet_2023mar.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_recognition_sface/face_recognition_sface_2021dec.onnx",
}

DETECTION_ENGINE_LABEL = "YuNet + SFace"

DETECT_MAX_WIDTH = int(os.environ.get("DETECT_MAX_WIDTH", "640"))
DETECT_SCORE_THRESHOLD = float(os.environ.get("DETECT_SCORE_THRESHOLD", "0.7"))
DETECT_NMS_THRESHOLD = float(os.environ.get("DETECT_NMS_THRESHOLD", "0.3"))

FACE_MATCH_TOLERANCE = float(os.environ.get("FACE_TOLERANCE", "0.45"))

CONSECUTIVE_FRAMES_REQUIRED = int(os.environ.get("CONSECUTIVE_FRAMES", "3"))
MAX_FRAME_GAP = int(os.environ.get("MAX_FRAME_GAP", "4"))
MIN_CONFIRM_SECONDS = float(os.environ.get("MIN_CONFIRM_SECONDS", "0.5"))
MATCH_WINDOW_SECONDS = float(os.environ.get("MATCH_WINDOW_SECONDS", "3.0"))

SAFE_COOLDOWN_SECONDS = int(os.environ.get("SAFE_COOLDOWN_SECONDS", "60"))

MIN_FACE_SAMPLES = int(os.environ.get("MIN_FACE_SAMPLES", "3"))
RECOMMENDED_FACE_SAMPLES = int(os.environ.get("RECOMMENDED_FACE_SAMPLES", "5"))
MAX_FACE_SAMPLES = int(os.environ.get("MAX_FACE_SAMPLES", "10"))

ENCODING_DTYPE = "float32"
ENCODING_DIMENSION = 128
ENCODING_MODEL_NAME = "sface-128"


# ----------------------------------------------------------------------------
# APPLICATION DEFAULTS
# ----------------------------------------------------------------------------

APP_SETTINGS = {
    "barangay_name": os.environ.get("BARANGAY_NAME", "Barangay Monitoring System"),
    "evacuation_center": os.environ.get("EVACUATION_CENTER", "Barangay Evacuation Center"),
    "detection_model": os.environ.get("DETECTION_MODEL", "yunet-sface"),
    "face_tolerance": FACE_MATCH_TOLERANCE,
    "consecutive_frames": CONSECUTIVE_FRAMES_REQUIRED,
    "camera_index": CAMERA_INDEX,
    "camera_mirror": CAMERA_MIRROR,
}

SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
