"""
Barangay Evacuation Monitoring System
"""

import csv
import hmac
import io
import os
import secrets
import shutil
import threading
import time
from datetime import datetime, timedelta
from functools import wraps

from flask import (Flask, Response, flash, g, jsonify, redirect,
                   render_template, request, send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import config
import db
import face_engine
from browser_camera_service import browser_camera_service
from camera_service import camera_service


app = Flask(__name__)
app.config["SECRET_KEY"] = config.SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = config.SESSION_COOKIE_SECURE
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(
    days=config.PERMANENT_SESSION_LIFETIME_DAYS
)

if config.TRUST_PROXY:
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(
        app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1
    )


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=()")
    return response


# =====================================================================
# CSRF PROTECTION
# =====================================================================


def get_csrf_token():
    """Return the per-session CSRF token, creating it when necessary."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["_csrf_token"] = token
    return token


app.jinja_env.globals["csrf_token"] = get_csrf_token


@app.before_request
def csrf_protect():
    if request.method in ("GET", "HEAD", "OPTIONS", "TRACE"):
        return None

    expected = session.get("_csrf_token")
    supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")

    if not expected or not supplied or not hmac.compare_digest(str(expected), str(supplied)):
        if request.path.startswith("/api/") or request.path.endswith("/photos") or request.is_json:
            return jsonify({"ok": False, "error": "Invalid or missing CSRF token."}), 400
        return render_template(
            "error.html",
            title="Session Expired",
            message="The page token was missing or invalid. Please go back, reload the page and try again.",
        ), 400
    return None


# =====================================================================
# LOGIN THROTTLING
# =====================================================================

_login_attempts = {}
_login_attempts_lock = threading.Lock()


def _login_throttle_key(username):
    return ((username or "").strip().lower(), request.remote_addr or "")


def _prune_login_attempts(now):
    cutoff = now - max(config.LOGIN_WINDOW_SECONDS, config.LOGIN_LOCKOUT_SECONDS) * 2
    for key, record in list(_login_attempts.items()):
        if record.get("last", 0) < cutoff and record.get("lock_until", 0) <= now:
            _login_attempts.pop(key, None)


def _login_locked_seconds(key, now):
    record = _login_attempts.get(key)
    if not record:
        return 0
    remaining = record.get("lock_until", 0) - now
    return int(remaining) + 1 if remaining > 0 else 0


def _record_login_failure(key, now):
    record = _login_attempts.get(key)
    if not record or now - record.get("first", now) > config.LOGIN_WINDOW_SECONDS:
        record = {"count": 0, "first": now, "lock_until": 0}
    record["count"] = record.get("count", 0) + 1
    record["last"] = now
    if record["count"] >= config.LOGIN_MAX_ATTEMPTS:
        record["count"] = 0
        record["first"] = now
        record["lock_until"] = now + config.LOGIN_LOCKOUT_SECONDS
    _login_attempts[key] = record


def _clear_login_failures(key):
    _login_attempts.pop(key, None)


# =====================================================================
# AUTH HELPERS
# =====================================================================


def current_user():
    if "user" not in session:
        return None
    if "_current_user" not in g:
        g._current_user = db.query_one(
            "SELECT u.*, b.name AS barangay_name, b.evacuation_center AS barangay_center "
            "FROM users u LEFT JOIN barangays b ON b.id = u.barangay_id WHERE u.id = %s",
            (session["user"]["id"],)
        )
    return g._current_user


def is_superadmin(user=None):
    user = user if user is not None else current_user()
    return bool(user and (user.get("role") or "").upper() == "SUPERADMIN")


SUPERADMIN_WORKSPACE_KEY = "superadmin_barangay_id"


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if session.get("user") is None or user is None:
            session.clear()
            return redirect(url_for("login", next=request.path))
        if not int(user.get("is_active", 1) or 0):
            session.clear()
            flash("This account has been disabled. Contact the superadmin.", "error")
            return redirect(url_for("login"))

        # A superadmin may enter a barangay workspace. Outside that workspace
        # the account stays on the system-administration pages.
        endpoint = request.endpoint or ""
        if is_superadmin(user) and not endpoint.startswith("superadmin_"):
            if not get_session_barangay_id():
                flash("Choose a barangay workspace to open its resident pages.", "info")
                return redirect(url_for("superadmin_dashboard"))
        return view(*args, **kwargs)
    return wrapped


def superadmin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not is_superadmin():
            flash("Superadmin access is required for that page.", "error")
            return redirect(url_for("dashboard"))
        return view(*args, **kwargs)
    return wrapped


def get_session_barangay_id():
    # The database is authoritative. Reading the cached session value first
    # would keep a reassigned admin in their old barangay until they log out.
    cu = current_user()
    if cu is not None:
        if is_superadmin(cu):
            selected = session.get(SUPERADMIN_WORKSPACE_KEY)
            if selected:
                try:
                    selected = int(selected)
                except (TypeError, ValueError):
                    selected = None
                if selected and db.get_barangay(selected):
                    return selected
                session.pop(SUPERADMIN_WORKSPACE_KEY, None)
            return None

        brgy_id = cu.get("barangay_id")
        if session.get("user") is not None:
            session["user"]["barangay_id"] = brgy_id
        return brgy_id

    user = session.get("user") or {}
    return user.get("barangay_id") or None


@app.context_processor
def inject_globals():
    settings = db.load_settings()
    active_event = None
    barangay = None
    workspace_barangay = None
    superadmin_barangays = []
    user = current_user()

    if session.get("user") and user:
        try:
            brgy_id = get_session_barangay_id()
            if brgy_id:
                active_event = ensure_active_event(create=False)
                barangay = db.get_barangay(brgy_id)
        except Exception:
            active_event = None
            barangay = None

        if is_superadmin(user):
            workspace_barangay = barangay
            try:
                superadmin_barangays = db.query_all(
                    "SELECT id, name FROM barangays ORDER BY name, id"
                )
            except Exception:
                superadmin_barangays = []

    return {
        "settings": settings,
        "current_user": user,
        "active_event": active_event,
        "barangay": barangay,
        "workspace_barangay": workspace_barangay,
        "superadmin_barangays": superadmin_barangays,
        "nav_active": request.endpoint or "",
        "min_face_samples": config.MIN_FACE_SAMPLES,
    }


# =====================================================================
# EVACUATION EVENT HELPERS
# =====================================================================


def ensure_active_event(create=True, barangay_id=None):
    """Return the active event for a barangay, creating one when needed.

    ``barangay_id`` must be passed when this is called outside a request
    context (for example from the camera service thread), because the Flask
    ``session`` is not available there.
    """
    brgy_id = barangay_id or get_session_barangay_id()
    if not brgy_id:
        return None
    row = db.query_one(
        "SELECT * FROM evacuation_events WHERE barangay_id = %s AND status = 'ACTIVE' "
        "ORDER BY id DESC LIMIT 1",
        (brgy_id,)
    )
    if row or not create:
        return row

    name = "Evacuation Event {date}".format(date=datetime.now().strftime("%b %d, %Y %H:%M"))
    total = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s", (brgy_id,), default=0)
    event_id, _ = db.execute(
        "INSERT INTO evacuation_events (barangay_id, event_name, status, total_registered) VALUES (%s, %s, 'ACTIVE', %s)",
        (brgy_id, name, total)
    )
    return db.query_one("SELECT * FROM evacuation_events WHERE id = %s", (event_id,))


def refresh_event_totals(event_id, barangay_id=None):
    if not event_id:
        return
    event = db.query_one("SELECT barangay_id FROM evacuation_events WHERE id = %s", (event_id,))
    brgy_id = event["barangay_id"] if event else (barangay_id or get_session_barangay_id())
    if not brgy_id:
        return
    safe = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s AND status = 'SAFE'", (brgy_id,), default=0)
    total = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s", (brgy_id,), default=0)
    db.execute(
        "UPDATE evacuation_events SET total_safe = %s, total_registered = %s WHERE id = %s",
        (safe, total, event_id)
    )


# =====================================================================
# CHECK-IN LOGIC
# =====================================================================


def save_snapshot(resident_code, jpeg_bytes, barangay_id=None):
    if not jpeg_bytes:
        return None
    filename = "{code}_{stamp}.jpg".format(
        code=resident_code,
        stamp=datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )
    folder = config.SNAPSHOT_FOLDER
    if barangay_id:
        folder = os.path.join(config.SNAPSHOT_FOLDER, str(barangay_id))
        os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, filename)
    try:
        with open(path, "wb") as handle:
            handle.write(jpeg_bytes)
    except OSError:
        return None
    if barangay_id:
        return os.path.join(str(barangay_id), filename).replace("\\", "/")
    return filename


def record_checkin(db_id, distance=None, method="FACE", snapshot=None):
    resident = db.query_one("SELECT * FROM residents WHERE id = %s", (db_id,))
    if resident is None:
        return None, False

    brgy_id = resident.get("barangay_id")
    if not brgy_id:
        # The camera thread has no Flask session, so there is nothing sensible
        # we could fall back to here.
        return None, False

    # Prevent duplicate check-in if already safe in this context
    if resident.get("status") == "SAFE":
        # still update last seen
        try:
            db.execute("UPDATE residents SET last_seen_at = NOW() WHERE id = %s", (resident["id"],))
        except Exception:
            pass
        return None, False

    # IMPORTANT: pass the barangay explicitly - this function is also called
    # from the camera thread, where session.get() raises a RuntimeError.
    event = ensure_active_event(barangay_id=brgy_id)

    # The record and the resident status must be committed together, otherwise
    # a crash between the two statements would leave an inconsistent database.
    # FOR UPDATE also prevents a manual and a camera check-in racing into two
    # records for the same resident.
    with db.connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT status FROM residents WHERE id = %s FOR UPDATE", (resident["id"],))
        current = cursor.fetchone()
        if current is None:
            cursor.close()
            return None, False
        if current[0] == "SAFE":
            # Still remember that the resident was seen, but do not log a
            # second check-in.
            cursor.execute("UPDATE residents SET last_seen_at = NOW() WHERE id = %s", (resident["id"],))
            cursor.close()
            return None, False

        cursor.execute(
            "INSERT INTO evacuation_records "
            "(barangay_id, event_id, resident_id, resident_code, fullname, family_name, "
            " status, confidence, method, snapshot) "
            "VALUES (%s, %s, %s, %s, %s, %s, 'SAFE', %s, %s, %s)",
            (
                brgy_id,
                event["id"] if event else None,
                resident["id"],
                resident["resident_id"],
                resident["fullname"],
                resident["family_name"],
                round(float(distance), 4) if distance is not None else None,
                method,
                snapshot,
            )
        )
        record_id = cursor.lastrowid
        cursor.execute(
            "UPDATE residents SET status = 'SAFE', last_seen_at = NOW() WHERE id = %s",
            (resident["id"],)
        )
        cursor.close()

    try:
        refresh_event_totals(event["id"] if event else None, brgy_id)
    except Exception:
        pass

    try:
        camera_service.log_event(
            "{name} checked in via {method} (distance {dist})".format(
                name=resident["fullname"],
                method=method,
                dist=("%.3f" % distance) if distance is not None else "n/a",
            ),
            barangay_id=brgy_id,
        )
    except Exception:
        pass

    return record_id, True


def handle_camera_confirmation(info, distance, jpeg_bytes):
    db_id = info.get("db_id")
    if db_id is None:
        return False

    resident = db.query_one("SELECT * FROM residents WHERE id = %s", (db_id,))
    if resident is None:
        return False

    if resident.get("status") == "SAFE":
        try:
            db.execute("UPDATE residents SET last_seen_at = NOW() WHERE id = %s", (db_id,))
        except Exception:
            pass
        return False

    brgy_id = resident.get("barangay_id") or info.get("barangay_id")
    snapshot = None
    if config.SAVE_CHECKIN_SNAPSHOTS:
        snapshot = save_snapshot(resident["resident_id"], jpeg_bytes, brgy_id)
    try:
        _record_id, created = record_checkin(db_id, distance=distance, method="FACE", snapshot=snapshot)
    except Exception:
        # Never leave an orphan image behind when the database insert failed.
        if snapshot:
            try:
                os.remove(os.path.join(config.SNAPSHOT_FOLDER, snapshot))
            except OSError:
                pass
        raise

    if not created and snapshot:
        # Another thread logged this resident in the meantime.
        try:
            os.remove(os.path.join(config.SNAPSHOT_FOLDER, snapshot))
        except OSError:
            pass
    return created


# These callbacks run inside camera threads / request threads, so they pass the
# barangay explicitly and must never depend on Flask's session object.
camera_service.on_confirmed = handle_camera_confirmation
browser_camera_service.on_confirmed = handle_camera_confirmation


def reset_camera_tracking(barangay_id):
    """Forget pending matches in both local and browser camera sessions."""
    camera_service.reset_tracking(barangay_id)
    browser_camera_service.reset_tracking(barangay_id)


def reset_camera_session(barangay_id):
    """Clear tracking and live detections for both camera modes."""
    camera_service.reset_session(barangay_id)
    browser_camera_service.reset_session(barangay_id)


# =====================================================================
# AUTH ROUTES
# =====================================================================


@app.route("/")
def index():
    if session.get("user"):
        endpoint = "superadmin_dashboard" if is_superadmin() else "dashboard"
        return redirect(url_for(endpoint))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    login_mode = request.values.get("mode") or "admin"
    if login_mode not in ("admin", "superadmin"):
        login_mode = "admin"
    next_url = (request.values.get("next") or "").strip()

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""

        throttle_key = _login_throttle_key(username)
        now = time.monotonic()
        with _login_attempts_lock:
            _prune_login_attempts(now)
            locked_seconds = _login_locked_seconds(throttle_key, now)

        if locked_seconds:
            flash(
                "Too many failed sign-in attempts. Try again in {0} seconds.".format(
                    locked_seconds
                ),
                "error",
            )
            return render_template(
                "login.html",
                title="Login",
                login_mode=login_mode,
                next_url=next_url,
            ), 429

        user = db.query_one(
            "SELECT u.*, b.name AS barangay_name FROM users u LEFT JOIN barangays b ON b.id = u.barangay_id WHERE u.username = %s",
            (username,)
        )
        role = (user.get("role") or "ADMIN").upper() if user else ""
        active = bool(user and int(user.get("is_active", 1) or 0))
        password_ok = bool(user and check_password_hash(user["password"], password))

        # The tab is only a UX hint; the database role always decides what
        # the account may do. Selecting the superadmin tab with a barangay
        # admin account is rejected without revealing which part was wrong.
        wrong_mode = login_mode == "superadmin" and role != "SUPERADMIN"

        if password_ok and active and not wrong_mode:
            with _login_attempts_lock:
                _clear_login_failures(throttle_key)

            # A fresh session prevents session fixation. The CSRF token is
            # regenerated automatically the next time a form is rendered.
            session.clear()
            session["user"] = {
                "id": user["id"],
                "username": user["username"],
                "barangay_id": user.get("barangay_id"),
                "role": role,
            }
            session.permanent = True
            get_csrf_token()
            flash("Welcome back, {name}.".format(name=user.get("fullname") or user["username"]), "success")

            if role == "SUPERADMIN":
                return redirect(url_for("superadmin_dashboard"))

            if (not next_url.startswith("/") or next_url.startswith("//")
                    or "\\" in next_url):
                next_url = url_for("dashboard")
            return redirect(next_url)

        with _login_attempts_lock:
            _record_login_failure(throttle_key, time.monotonic())

        flash("Invalid username or password.", "error")

    return render_template(
        "login.html",
        title="Login",
        login_mode=login_mode,
        next_url=next_url,
    )


@app.route("/logout")
def logout():
    user = current_user()
    if user and user.get("id"):
        try:
            brgy_id = get_session_barangay_id()
            if brgy_id:
                browser_camera_service.stop_session(brgy_id, user["id"])
        except Exception:
            pass
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for("login"))


# =====================================================================
# SUPERADMIN - BARANGAY AND ACCOUNT MANAGEMENT
# =====================================================================


def superadmin_account_redirect(user):
    if user and user.get("barangay_id"):
        return redirect(url_for("superadmin_edit_barangay", barangay_pk=user["barangay_id"]))
    return redirect(url_for("superadmin_dashboard"))


def _barangay_file_count(barangay_pk):
    """Count photo and snapshot files stored on disk for a barangay."""
    total = 0
    for root in (
        os.path.join(config.RESIDENT_PHOTO_FOLDER, str(barangay_pk)),
        os.path.join(config.SNAPSHOT_FOLDER, str(barangay_pk)),
    ):
        try:
            for _dirpath, _dirnames, filenames in os.walk(root):
                total += len(filenames)
        except OSError:
            pass
    return total


def barangay_delete_summary(barangay_pk):
    """What deleting a barangay would remove, shown before confirming."""
    return {
        "admins": db.query_value(
            "SELECT COUNT(*) FROM users WHERE barangay_id = %s AND role = 'ADMIN'",
            (barangay_pk,),
            default=0,
        ),
        "residents": db.query_value(
            "SELECT COUNT(*) FROM residents WHERE barangay_id = %s",
            (barangay_pk,),
            default=0,
        ),
        "encodings": db.query_value(
            "SELECT COUNT(*) FROM face_encodings fe "
            "JOIN residents r ON r.id = fe.resident_id "
            "WHERE r.barangay_id = %s",
            (barangay_pk,),
            default=0,
        ),
        "events": db.query_value(
            "SELECT COUNT(*) FROM evacuation_events WHERE barangay_id = %s",
            (barangay_pk,),
            default=0,
        ),
        "records": db.query_value(
            "SELECT COUNT(*) FROM evacuation_records WHERE barangay_id = %s",
            (barangay_pk,),
            default=0,
        ),
        "files": _barangay_file_count(barangay_pk),
    }


@app.route("/superadmin")
@login_required
@superadmin_required
def superadmin_dashboard():
    barangays = db.query_all(
        "SELECT b.*, "
        "(SELECT COUNT(*) FROM residents r WHERE r.barangay_id = b.id) AS resident_count, "
        "(SELECT COUNT(*) FROM users u WHERE u.barangay_id = b.id) AS account_count "
        "FROM barangays b ORDER BY b.name, b.id"
    )
    superadmins = db.query_all(
        "SELECT id, username, fullname, is_active, created_at "
        "FROM users WHERE role = 'SUPERADMIN' ORDER BY username"
    )
    stats = {
        "barangays": len(barangays),
        "residents": db.query_value("SELECT COUNT(*) FROM residents", default=0),
        "admins": db.query_value(
            "SELECT COUNT(*) FROM users WHERE role = 'ADMIN'", default=0
        ),
        "superadmins": len(superadmins),
    }
    return render_template(
        "superadmin.html",
        title="System Administration",
        barangays=barangays,
        superadmins=superadmins,
        stats=stats,
    )


@app.route("/superadmin/workspace", methods=["POST"])
@login_required
@superadmin_required
def superadmin_open_workspace():
    raw = (request.form.get("barangay_id") or "").strip()
    try:
        brgy_id = int(raw)
    except (TypeError, ValueError):
        brgy_id = None

    barangay = db.get_barangay(brgy_id) if brgy_id else None
    if not barangay:
        flash("Choose a valid barangay workspace.", "error")
        return redirect(url_for("superadmin_dashboard"))

    user = current_user() or {}
    old_brgy_id = get_session_barangay_id()
    if old_brgy_id and user.get("id"):
        browser_camera_service.stop_session(old_brgy_id, user["id"])

    session[SUPERADMIN_WORKSPACE_KEY] = brgy_id
    flash("Now viewing {0} as superadmin.".format(barangay["name"]), "success")
    return redirect(url_for("dashboard"))


@app.route("/superadmin/workspace/exit", methods=["POST"])
@login_required
@superadmin_required
def superadmin_exit_workspace():
    user = current_user() or {}
    old_brgy_id = get_session_barangay_id()
    if old_brgy_id and user.get("id"):
        browser_camera_service.stop_session(old_brgy_id, user["id"])
    session.pop(SUPERADMIN_WORKSPACE_KEY, None)
    flash("Exited the barangay workspace.", "info")
    return redirect(url_for("superadmin_dashboard"))


@app.route("/superadmin/barangays", methods=["POST"])
@login_required
@superadmin_required
def superadmin_create_barangay():
    name = (request.form.get("name") or "").strip()
    center = (request.form.get("evacuation_center") or "").strip() or None
    camera_raw = (request.form.get("camera_index") or "0").strip()

    if not name:
        flash("Barangay name is required.", "error")
        return redirect(url_for("superadmin_dashboard"))

    try:
        camera_index = int(camera_raw)
        if camera_index < 0 or camera_index > 32:
            raise ValueError
    except ValueError:
        flash("Camera index must be a number between 0 and 32.", "error")
        return redirect(url_for("superadmin_dashboard"))

    brgy_id, _ = db.execute(
        "INSERT INTO barangays (name, evacuation_center, camera_index) VALUES (%s, %s, %s)",
        (name, center, camera_index),
    )
    flash("Barangay '{0}' created. Add at least one admin account.".format(name), "success")
    return redirect(url_for("superadmin_edit_barangay", barangay_pk=brgy_id))


@app.route("/superadmin/barangays/<int:barangay_pk>/edit", methods=["GET", "POST"])
@login_required
@superadmin_required
def superadmin_edit_barangay(barangay_pk):
    barangay = db.get_barangay(barangay_pk)
    if not barangay:
        flash("Barangay not found.", "error")
        return redirect(url_for("superadmin_dashboard"))

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        center = (request.form.get("evacuation_center") or "").strip() or None
        camera_raw = (request.form.get("camera_index") or "0").strip()

        if not name:
            flash("Barangay name is required.", "error")
        else:
            try:
                camera_index = int(camera_raw)
                if camera_index < 0 or camera_index > 32:
                    raise ValueError
            except ValueError:
                flash("Camera index must be a number between 0 and 32.", "error")
            else:
                db.execute(
                    "UPDATE barangays SET name = %s, evacuation_center = %s, camera_index = %s "
                    "WHERE id = %s",
                    (name, center, camera_index, barangay_pk),
                )
                flash("Barangay details updated.", "success")
                return redirect(url_for("superadmin_edit_barangay", barangay_pk=barangay_pk))

    admins = db.query_all(
        "SELECT id, username, fullname, role, is_active, created_at "
        "FROM users WHERE barangay_id = %s ORDER BY username",
        (barangay_pk,),
    )
    return render_template(
        "superadmin_barangay.html",
        title=barangay["name"],
        barangay=barangay,
        admins=admins,
        delete_summary=barangay_delete_summary(barangay_pk),
    )


@app.route("/superadmin/barangays/<int:barangay_pk>/delete", methods=["POST"])
@login_required
@superadmin_required
def superadmin_delete_barangay(barangay_pk):
    barangay = db.get_barangay(barangay_pk)
    if not barangay:
        flash("Barangay not found. It may already have been deleted.", "error")
        return redirect(url_for("superadmin_dashboard"))

    edit_url = url_for("superadmin_edit_barangay", barangay_pk=barangay_pk)
    confirmation = (request.form.get("confirm") or "").strip()
    password = request.form.get("password") or ""
    user = current_user() or {}

    if confirmation != "DELETE":
        flash('Type DELETE exactly to confirm the deletion. Nothing was deleted.', "error")
        return redirect(edit_url)

    if not password or not check_password_hash(user.get("password") or "", password):
        camera_service.log_event(
            "Rejected deletion of barangay '{0}' (id={1}) by '{2}': "
            "incorrect superadmin password.".format(
                barangay.get("name"), barangay_pk, user.get("username") or "unknown"
            ),
            "WARNING",
            barangay_pk,
        )
        flash("The superadmin password is incorrect. Nothing was deleted.", "error")
        return redirect(edit_url)

    summary = barangay_delete_summary(barangay_pk)

    # Remove children before the barangay row. Every one of these foreign keys
    # uses ON DELETE RESTRICT, so the order matters and the whole thing runs in
    # one transaction: a failure leaves the barangay untouched.
    try:
        with db.connection() as conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                "SELECT id, name FROM barangays WHERE id = %s FOR UPDATE",
                (barangay_pk,),
            )
            if cursor.fetchone() is None:
                raise RuntimeError("The barangay disappeared during deletion")

            cursor.execute(
                "DELETE fe FROM face_encodings fe "
                "JOIN residents r ON r.id = fe.resident_id "
                "WHERE r.barangay_id = %s",
                (barangay_pk,),
            )
            cursor.execute(
                "DELETE FROM evacuation_records WHERE barangay_id = %s",
                (barangay_pk,),
            )
            cursor.execute(
                "DELETE FROM evacuation_events WHERE barangay_id = %s",
                (barangay_pk,),
            )
            cursor.execute(
                "DELETE FROM residents WHERE barangay_id = %s",
                (barangay_pk,),
            )
            cursor.execute(
                "DELETE FROM users WHERE barangay_id = %s",
                (barangay_pk,),
            )
            cursor.execute("DELETE FROM barangays WHERE id = %s", (barangay_pk,))
            if cursor.rowcount != 1:
                raise RuntimeError("The barangay row was not removed")
            cursor.close()
    except Exception:
        app.logger.exception("Could not delete barangay %s", barangay_pk)
        flash("The barangay could not be deleted. Nothing was changed.", "error")
        return redirect(edit_url)

    # The database is committed. Clean up what SQL cannot reach.
    try:
        camera_service.stop_camera(barangay_pk)
    except Exception:
        app.logger.exception("Could not stop the local camera for barangay %s", barangay_pk)
    try:
        browser_camera_service.stop_barangay(barangay_pk)
    except Exception:
        app.logger.exception("Could not stop browser cameras for barangay %s", barangay_pk)

    for folder in (
        os.path.join(config.RESIDENT_PHOTO_FOLDER, str(barangay_pk)),
        os.path.join(config.SNAPSHOT_FOLDER, str(barangay_pk)),
    ):
        try:
            if os.path.isdir(folder):
                shutil.rmtree(folder)
        except Exception:
            app.logger.exception("Could not remove %s", folder)

    try:
        face_engine.registry.reload()
    except Exception:
        app.logger.exception("Could not reload the face registry after deleting a barangay")

    try:
        workspace_id = int(session.get(SUPERADMIN_WORKSPACE_KEY) or 0)
    except (TypeError, ValueError):
        workspace_id = 0
    if workspace_id == barangay_pk:
        session.pop(SUPERADMIN_WORKSPACE_KEY, None)

    message = (
        "Barangay '{name}' (id={id}) permanently deleted by superadmin '{user}': "
        "{admins} admin, {residents} resident(s), {encodings} face encoding(s), "
        "{events} event(s), {records} record(s), {files} file(s)."
    ).format(
        name=barangay.get("name"),
        id=barangay_pk,
        user=user.get("username") or "unknown",
        **summary
    )
    camera_service.log_event(message, "WARNING", None)
    app.logger.warning(message)

    flash(
        'Barangay "{0}" and all of its accounts, residents, events, records '
        "and photos were deleted.".format(barangay.get("name")),
        "success",
    )
    return redirect(url_for("superadmin_dashboard"))


@app.route("/superadmin/barangays/<int:barangay_pk>/admins", methods=["POST"])
@login_required
@superadmin_required
def superadmin_create_admin(barangay_pk):
    barangay = db.get_barangay(barangay_pk)
    if not barangay:
        flash("Barangay not found.", "error")
        return redirect(url_for("superadmin_dashboard"))

    # Each barangay has exactly one administrator account. Check the database
    # as well as the page, so a hand-crafted POST cannot add a second one.
    existing_admin = db.query_one(
        "SELECT username FROM users WHERE barangay_id = %s AND role = 'ADMIN' LIMIT 1",
        (barangay_pk,),
    )
    if existing_admin:
        flash(
            "{0} already has its administrator account ('{1}'). "
            "Edit that account instead.".format(
                barangay.get("name") or "This barangay",
                existing_admin["username"],
            ),
            "error",
        )
        return redirect(url_for("superadmin_edit_barangay", barangay_pk=barangay_pk))

    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    fullname = (request.form.get("fullname") or "").strip() or "Barangay Administrator"

    if not username:
        flash("Username is required.", "error")
    elif len(password) < 4:
        flash("Please use a password with at least 4 characters.", "error")
    elif db.query_one("SELECT id FROM users WHERE username = %s", (username,)):
        flash("That username is already in use.", "error")
    else:
        db.execute(
            "INSERT INTO users (barangay_id, username, password, fullname, role, is_active) "
            "VALUES (%s, %s, %s, %s, 'ADMIN', 1)",
            (barangay_pk, username, generate_password_hash(password), fullname),
        )
        flash("Admin account '{0}' created.".format(username), "success")

    return redirect(url_for("superadmin_edit_barangay", barangay_pk=barangay_pk))


@app.route("/superadmin/superadmins", methods=["POST"])
@login_required
@superadmin_required
def superadmin_create_superadmin():
    existing_superadmin = db.query_one(
        "SELECT username FROM users WHERE role = 'SUPERADMIN' ORDER BY id LIMIT 1"
    )
    if existing_superadmin:
        flash(
            "A superadmin account already exists ('{0}'). "
            "Edit that account instead.".format(existing_superadmin["username"]),
            "error",
        )
        return redirect(url_for("superadmin_dashboard"))

    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    fullname = (request.form.get("fullname") or "").strip() or "System Superadmin"

    if not username:
        flash("Username is required.", "error")
    elif len(password) < 4:
        flash("Please use a password with at least 4 characters.", "error")
    elif db.query_one("SELECT id FROM users WHERE username = %s", (username,)):
        flash("That username is already in use.", "error")
    else:
        db.execute(
            "INSERT INTO users (barangay_id, username, password, fullname, role, is_active) "
            "VALUES (NULL, %s, %s, %s, 'SUPERADMIN', 1)",
            (username, generate_password_hash(password), fullname),
        )
        flash("Superadmin account '{0}' created.".format(username), "success")

    return redirect(url_for("superadmin_dashboard"))


@app.route("/superadmin/users/<int:user_pk>/edit", methods=["GET", "POST"])
@login_required
@superadmin_required
def superadmin_edit_user(user_pk):
    target = db.query_one(
        "SELECT u.id, u.username, u.fullname, u.role, u.barangay_id, u.is_active, "
        "u.created_at, b.name AS barangay_name "
        "FROM users u LEFT JOIN barangays b ON b.id = u.barangay_id "
        "WHERE u.id = %s",
        (user_pk,),
    )
    if not target:
        flash("Account not found.", "error")
        return redirect(url_for("superadmin_dashboard"))

    target_is_superadmin = (target.get("role") or "").upper() == "SUPERADMIN"
    barangays = db.query_all("SELECT id, name FROM barangays ORDER BY name, id")
    back_url = (
        url_for("superadmin_edit_barangay", barangay_pk=target["barangay_id"])
        if target.get("barangay_id")
        else url_for("superadmin_dashboard")
    )

    if request.method == "POST":
        errors = []
        username = (request.form.get("username") or "").strip()
        fullname = (request.form.get("fullname") or "").strip()
        password = request.form.get("password") or ""
        selected_brgy = target.get("barangay_id")

        if target_is_superadmin:
            selected_brgy = None
        else:
            try:
                selected_brgy = int((request.form.get("barangay_id") or "").strip())
            except ValueError:
                selected_brgy = None
            if not selected_brgy or not db.get_barangay(selected_brgy):
                errors.append("Choose a valid barangay for this admin.")

        # A barangay has exactly one administrator account. Reassigning an
        # admin into a barangay that already has one would create a second.
        if (
            not target_is_superadmin
            and selected_brgy
            and selected_brgy != target.get("barangay_id")
        ):
            occupied = db.query_one(
                "SELECT username FROM users WHERE barangay_id = %s "
                "AND role = 'ADMIN' AND id <> %s LIMIT 1",
                (selected_brgy, user_pk),
            )
            if occupied:
                occupied_barangay = db.get_barangay(selected_brgy) or {}
                errors.append(
                    "{0} already has its administrator account ('{1}').".format(
                        occupied_barangay.get("name") or "That barangay",
                        occupied["username"],
                    )
                )

        if not username:
            errors.append("Username is required.")
        elif db.query_one(
            "SELECT id FROM users WHERE username = %s AND id <> %s",
            (username, user_pk),
        ):
            errors.append("That username is already in use.")

        if password and len(password) < 4:
            errors.append("Please use a password with at least 4 characters.")

        if errors:
            for message in errors:
                flash(message, "error")
            return render_template(
                "superadmin_user_edit.html",
                title="Edit Account",
                account=target,
                barangays=barangays,
                target_is_superadmin=target_is_superadmin,
                back_url=back_url,
                form=request.form,
                is_self=user_pk == session["user"]["id"],
            )

        fullname = fullname or target.get("fullname") or (
            "System Superadmin" if target_is_superadmin else "Barangay Administrator"
        )
        if password:
            db.execute(
                "UPDATE users SET username = %s, fullname = %s, barangay_id = %s, "
                "password = %s WHERE id = %s",
                (username, fullname, selected_brgy, generate_password_hash(password), user_pk),
            )
        else:
            db.execute(
                "UPDATE users SET username = %s, fullname = %s, barangay_id = %s "
                "WHERE id = %s",
                (username, fullname, selected_brgy, user_pk),
            )

        if user_pk == session["user"]["id"]:
            session["user"]["username"] = username
            session["user"]["barangay_id"] = selected_brgy

        flash("Account '{0}' updated.".format(username), "success")
        return redirect(url_for("superadmin_edit_user", user_pk=user_pk))

    return render_template(
        "superadmin_user_edit.html",
        title="Edit Account",
        account=target,
        barangays=barangays,
        target_is_superadmin=target_is_superadmin,
        back_url=back_url,
        form=None,
        is_self=user_pk == session["user"]["id"],
    )


@app.route("/superadmin/users/<int:user_pk>/password", methods=["POST"])
@login_required
@superadmin_required
def superadmin_reset_password(user_pk):
    target = db.query_one(
        "SELECT id, username, role, barangay_id FROM users WHERE id = %s", (user_pk,)
    )
    if not target:
        flash("Account not found.", "error")
        return redirect(url_for("superadmin_dashboard"))

    password = request.form.get("password") or ""
    if len(password) < 4:
        flash("Please use a password with at least 4 characters.", "error")
    else:
        db.execute(
            "UPDATE users SET password = %s WHERE id = %s",
            (generate_password_hash(password), user_pk),
        )
        flash("Password updated for '{0}'.".format(target["username"]), "success")

    return superadmin_account_redirect(target)


@app.route("/superadmin/users/<int:user_pk>/toggle", methods=["POST"])
@login_required
@superadmin_required
def superadmin_toggle_user(user_pk):
    target = db.query_one(
        "SELECT id, username, role, barangay_id, is_active FROM users WHERE id = %s",
        (user_pk,),
    )
    if not target:
        flash("Account not found.", "error")
        return redirect(url_for("superadmin_dashboard"))

    if target["id"] == session["user"]["id"]:
        flash("You cannot disable your own account.", "error")
        return superadmin_account_redirect(target)

    currently_active = bool(int(target.get("is_active", 1) or 0))
    if currently_active and (target.get("role") or "").upper() == "SUPERADMIN":
        active_superadmins = db.query_value(
            "SELECT COUNT(*) FROM users WHERE role = 'SUPERADMIN' AND is_active = 1",
            default=0,
        )
        if active_superadmins <= 1:
            flash("At least one active superadmin is required.", "error")
            return superadmin_account_redirect(target)

    db.execute(
        "UPDATE users SET is_active = %s WHERE id = %s",
        (0 if currently_active else 1, user_pk),
    )
    flash(
        "Account '{0}' {1}.".format(
            target["username"], "disabled" if currently_active else "enabled"
        ),
        "success",
    )
    return superadmin_account_redirect(target)


# =====================================================================
# DASHBOARD
# =====================================================================


@app.route("/dashboard")
@login_required
def dashboard():
    brgy_id = get_session_barangay_id()
    if not brgy_id:
        flash("No barangay assigned to this account.", "error")
        return redirect(url_for("logout"))

    event = ensure_active_event()

    total = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s", (brgy_id,), default=0)
    safe = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s AND status = 'SAFE'", (brgy_id,), default=0)
    awaiting = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s AND status = 'NOT EVACUATED'", (brgy_id,), default=0)
    enrolled = db.query_value("SELECT COUNT(DISTINCT e.resident_id) FROM face_encodings e JOIN residents r ON r.id = e.resident_id WHERE r.barangay_id = %s", (brgy_id,), default=0)

    today_safe = db.query_value(
        "SELECT COUNT(*) FROM evacuation_records WHERE barangay_id = %s AND DATE(checkin_time) = CURDATE()",
        (brgy_id,),
        default=0,
    )

    families = db.query_all(
        "SELECT family_name, COUNT(*) AS members, SUM(CASE WHEN status = 'SAFE' THEN 1 ELSE 0 END) AS safe_members "
        "FROM residents WHERE barangay_id = %s GROUP BY family_name ORDER BY family_name",
        (brgy_id,)
    )

    recent = db.query_all(
        "SELECT er.*, r.resident_id AS code FROM evacuation_records er "
        "LEFT JOIN residents r ON r.id = er.resident_id "
        "WHERE er.barangay_id = %s "
        "ORDER BY er.id DESC LIMIT 12",
        (brgy_id,)
    )

    pending = db.query_all(
        "SELECT id, resident_id, fullname, family_name, photo_count "
        "FROM residents WHERE barangay_id = %s AND status <> 'SAFE' "
        "ORDER BY fullname LIMIT 10",
        (brgy_id,)
    )

    return render_template(
        "dashboard.html",
        title="Dashboard",
        stats={
            "total": total,
            "safe": safe,
            "awaiting": awaiting,
            "enrolled": enrolled,
            "today_safe": today_safe,
        },
        families=families,
        recent=recent,
        pending=pending,
        event=event,
    )


# =====================================================================
# RESIDENT REGISTRATION
# =====================================================================


def next_resident_code(brgy_id):
    count = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s", (brgy_id,), default=0)
    index = count + 1
    while db.query_one(
        "SELECT id FROM residents WHERE barangay_id = %s AND resident_id = %s",
        (brgy_id, "RES-{0:04d}".format(index))
    ):
        index += 1
    return "RES-{0:04d}".format(index)


@app.route("/register", methods=["GET", "POST"])
@login_required
def register():
    brgy_id = get_session_barangay_id()
    if not brgy_id:
        flash("No barangay assigned.", "error")
        return redirect(url_for("logout"))

    families = db.query_all("SELECT DISTINCT family_name FROM residents WHERE barangay_id = %s AND family_name IS NOT NULL AND family_name != '' ORDER BY family_name", (brgy_id,))

    if request.method == "POST":
        fullname = (request.form.get("fullname") or "").strip()
        age = request.form.get("age")
        gender = request.form.get("gender")
        contact = (request.form.get("contact") or "").strip()
        address = (request.form.get("address") or "").strip()
        family_name = (request.form.get("family_name") or "").strip()
        notes = (request.form.get("notes") or "").strip()

        if not fullname:
            flash("Full name is required.", "error")
            return render_template("register.html", title="Register Resident", families=families, form=request.form)
        if not family_name:
            flash("Family name is required.", "error")
            return render_template("register.html", title="Register Resident", families=families, form=request.form)

        code = next_resident_code(brgy_id)

        resident_id, _ = db.execute(
            "INSERT INTO residents (barangay_id, resident_id, fullname, age, gender, contact, address, family_name, notes, status) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'NOT EVACUATED')",
            (
                brgy_id,
                code,
                fullname,
                int(age) if age and str(age).isdigit() else None,
                gender,
                contact,
                address,
                family_name,
                notes,
            )
        )

        try:
            ev = ensure_active_event(create=False, barangay_id=brgy_id)
            if ev:
                refresh_event_totals(ev["id"], brgy_id)
        except Exception:
            app.logger.exception("Could not refresh the event totals after registration")

        flash("Resident {code} created. Now capture at least {min} photos.".format(code=code, min=config.MIN_FACE_SAMPLES), "success")
        return redirect(url_for("enroll_resident", resident_pk=resident_id))

    return render_template("register.html", title="Register Resident", families=families, form={})


@app.route("/residents/<int:resident_pk>/edit", methods=["GET", "POST"])
@login_required
def edit_resident(resident_pk):
    brgy_id = get_session_barangay_id()
    resident = db.query_one(
        "SELECT * FROM residents WHERE id = %s AND barangay_id = %s",
        (resident_pk, brgy_id),
    )
    if resident is None:
        flash("Resident not found.", "error")
        return redirect(url_for("residents"))

    families = db.query_all(
        "SELECT DISTINCT family_name FROM residents "
        "WHERE barangay_id = %s AND family_name IS NOT NULL AND family_name != '' "
        "ORDER BY family_name",
        (brgy_id,),
    )

    if request.method == "POST":
        fullname = (request.form.get("fullname") or "").strip()
        family_name = (request.form.get("family_name") or "").strip()
        gender = request.form.get("gender") or ""
        contact = (request.form.get("contact") or "").strip()
        address = (request.form.get("address") or "").strip()
        notes = (request.form.get("notes") or "").strip()

        if not fullname or not family_name:
            flash("Full name and family name are required.", "error")
            return render_template(
                "edit_resident.html", title="Edit Resident",
                resident=resident, form=request.form, families=families,
            )

        age = None
        age_raw = (request.form.get("age") or "").strip()
        if age_raw:
            try:
                age = int(age_raw)
            except ValueError:
                age = -1
            if age < 0 or age > 120:
                flash("Age must be a number between 0 and 120.", "error")
                return render_template(
                    "edit_resident.html", title="Edit Resident",
                    resident=resident, form=request.form, families=families,
                )

        db.execute(
            "UPDATE residents SET fullname = %s, age = %s, gender = %s, contact = %s, "
            "address = %s, family_name = %s, notes = %s "
            "WHERE id = %s AND barangay_id = %s",
            (fullname, age, gender, contact, address, family_name, notes, resident_pk, brgy_id),
        )

        # The camera overlay/feed reads names from this in-memory registry.
        try:
            face_engine.registry.reload()
        except Exception:
            app.logger.exception("Could not reload the face registry after editing a resident")

        flash("{name}'s information was updated.".format(name=fullname), "success")
        return redirect(url_for("residents"))

    return render_template(
        "edit_resident.html", title="Edit Resident",
        resident=resident, form=resident, families=families,
    )


@app.route("/residents/<int:resident_pk>/enroll", methods=["GET"])
@login_required
def enroll_resident(resident_pk):
    brgy_id = get_session_barangay_id()
    resident = db.query_one("SELECT * FROM residents WHERE id = %s AND barangay_id = %s", (resident_pk, brgy_id))
    if resident is None:
        flash("Resident not found.", "error")
        return redirect(url_for("residents"))

    return render_template(
        "enroll.html",
        title="Capture Photos",
        resident=resident,
        min_samples=config.MIN_FACE_SAMPLES,
        recommended=config.RECOMMENDED_FACE_SAMPLES,
        max_samples=config.MAX_FACE_SAMPLES,
        photo_total=db.query_value("SELECT COUNT(*) FROM face_encodings WHERE resident_id = %s", (resident["id"],), default=0),
    )


@app.route("/residents/<int:resident_pk>/photos", methods=["POST"])
@login_required
def upload_photo(resident_pk):
    brgy_id = get_session_barangay_id()
    resident = db.query_one("SELECT * FROM residents WHERE id = %s AND barangay_id = %s", (resident_pk, brgy_id))
    if resident is None:
        return jsonify({"ok": False, "error": "Resident not found"}), 404

    photo = request.files.get("photo")
    if photo is None or photo.filename == "":
        return jsonify({"ok": False, "error": "No photo received"}), 400

    total = db.query_value("SELECT COUNT(*) FROM face_encodings WHERE resident_id = %s", (resident["id"],), default=0)
    if total >= config.MAX_FACE_SAMPLES:
        return jsonify({"ok": False, "total": total, "error": "Maximum of {m} photos per resident reached.".format(m=config.MAX_FACE_SAMPLES)}), 409

    # Validate and encode the upload before writing anything to disk, so photos
    # without a face (or files that are not images) never pile up in uploads/.
    data = photo.read()
    if not data:
        return jsonify({"ok": False, "error": "The uploaded file is empty."}), 400

    image = face_engine.decode_image_bytes(data)
    if image is None:
        return jsonify({"ok": False, "error": "That file is not a valid image."}), 400

    encoding = face_engine.encode_image_array(image)
    if encoding is None:
        return jsonify({
            "ok": True,
            "stored": 0,
            "failed": 1,
            "total": total,
            "max": config.MAX_FACE_SAMPLES,
            "message": "No face was detected in that photo.",
        })

    folder = os.path.join(config.RESIDENT_PHOTO_FOLDER, str(brgy_id), resident["resident_id"])
    os.makedirs(folder, exist_ok=True)

    index = 1
    while os.path.exists(os.path.join(folder, "photo_{0}.jpg".format(index))):
        index += 1
    path = os.path.join(folder, "photo_{0}.jpg".format(index))

    with open(path, "wb") as handle:
        handle.write(data)

    try:
        face_engine.store_encoding(resident["id"], encoding)
    except Exception:
        # Do not leave a photo behind when its encoding could not be stored.
        try:
            os.remove(path)
        except OSError:
            pass
        raise

    total = db.query_value("SELECT COUNT(*) FROM face_encodings WHERE resident_id = %s", (resident["id"],), default=0)
    db.execute("UPDATE residents SET photo_count = %s WHERE id = %s", (total, resident["id"]))

    return jsonify({
        "ok": True,
        "stored": 1,
        "failed": 0,
        "total": total,
        "max": config.MAX_FACE_SAMPLES,
        "message": "Face registered from photo {n}.".format(n=index),
    })


@app.route("/residents/<int:resident_pk>/finalize", methods=["POST"])
@login_required
def finalize_enrollment(resident_pk):
    brgy_id = get_session_barangay_id()
    resident = db.query_one("SELECT * FROM residents WHERE id = %s AND barangay_id = %s", (resident_pk, brgy_id))
    if resident is None:
        flash("Resident not found.", "error")
        return redirect(url_for("residents"))

    total = db.query_value("SELECT COUNT(*) FROM face_encodings WHERE resident_id = %s", (resident["id"],), default=0)
    if total < config.MIN_FACE_SAMPLES:
        flash("Only {n} usable face photo(s) so far - at least {m} are needed.".format(n=total, m=config.MIN_FACE_SAMPLES), "error")
        return redirect(url_for("enroll_resident", resident_pk=resident_pk))

    db.execute("UPDATE residents SET photo_count = %s WHERE id = %s", (total, resident["id"]))
    try:
        face_engine.registry.reload()
    except Exception:
        app.logger.exception("Could not reload the face registry")

    flash("{name} is now enrolled for face recognition ({n} photos).".format(name=resident["fullname"], n=total), "success")
    return redirect(url_for("residents"))


# =====================================================================
# RESIDENTS
# =====================================================================


@app.route("/residents")
@login_required
def residents():
    brgy_id = get_session_barangay_id()
    if not brgy_id:
        flash("No barangay assigned.", "error")
        return redirect(url_for("logout"))

    search = (request.args.get("q") or "").strip()
    status = (request.args.get("status") or "").strip()
    family = (request.args.get("family") or "").strip()

    sql = (
        "SELECT r.*, "
        "       (SELECT COUNT(*) FROM face_encodings e WHERE e.resident_id = r.id) AS faces, "
        "       (SELECT COUNT(*) FROM evacuation_records er WHERE er.resident_id = r.id) AS checkins "
        "FROM residents r "
        "WHERE r.barangay_id = %s "
    )
    params = [brgy_id]

    if search:
        sql += "AND (r.fullname LIKE %s OR r.resident_id LIKE %s OR r.family_name LIKE %s) "
        params += ["%{0}%".format(search)] * 3
    if status:
        sql += "AND r.status = %s "
        params.append(status)
    if family:
        sql += "AND r.family_name = %s "
        params.append(family)

    sql += "ORDER BY r.family_name, r.fullname"

    rows = db.query_all(sql, params)
    families = db.query_all("SELECT DISTINCT family_name FROM residents WHERE barangay_id = %s AND family_name IS NOT NULL AND family_name != '' ORDER BY family_name", (brgy_id,))

    # group like v1
    grouped = {}
    for row in rows:
        fn = row.get("family_name") or "Unassigned"
        grouped.setdefault(fn, []).append(row)

    return render_template(
        "residents.html", title="Residents", grouped=grouped, families=families, search=search, status=status, family=family
    )


@app.route("/residents/<int:resident_pk>/status", methods=["POST"])
@login_required
def update_resident_status(resident_pk):
    brgy_id = get_session_barangay_id()
    resident = db.query_one("SELECT * FROM residents WHERE id = %s AND barangay_id = %s", (resident_pk, brgy_id))
    if resident is None:
        flash("Resident not found.", "error")
        return redirect(url_for("residents"))

    action = request.form.get("action")

    if action == "safe":
        record_id, _created = record_checkin(resident_pk, distance=None, method="MANUAL")
        if record_id:
            flash("{name} was manually marked as SAFE.".format(name=resident["fullname"]), "success")
        else:
            flash("{name} is already marked as SAFE.".format(name=resident["fullname"]), "info")
    elif action == "reset":
        db.execute(
            "UPDATE residents SET status = 'NOT EVACUATED', last_seen_at = NULL "
            "WHERE id = %s AND barangay_id = %s",
            (resident_pk, brgy_id),
        )
        reset_camera_tracking(brgy_id)
        flash("{name} was reset to NOT EVACUATED.".format(name=resident["fullname"]), "info")
    elif action == "missing":
        db.execute("UPDATE residents SET status = 'MISSING' WHERE id = %s AND barangay_id = %s", (resident_pk, brgy_id))
        reset_camera_tracking(brgy_id)
        flash("{name} was flagged as MISSING.".format(name=resident["fullname"]), "info")
    elif action == "reenroll":
        db.execute("DELETE FROM face_encodings WHERE resident_id = %s", (resident_pk,))
        db.execute("UPDATE residents SET photo_count = 0 WHERE id = %s AND barangay_id = %s", (resident_pk, brgy_id))
        try:
            folder = os.path.join(config.RESIDENT_PHOTO_FOLDER, str(brgy_id), resident["resident_id"])
            if os.path.isdir(folder):
                shutil.rmtree(folder)
        except Exception:
            app.logger.exception("Could not remove the old resident photos")
        try:
            face_engine.registry.reload()
        except Exception:
            app.logger.exception("Could not reload the face registry")
        reset_camera_tracking(brgy_id)
        flash("Face data cleared. Capture new photos for {name}.".format(name=resident["fullname"]), "info")
        return redirect(url_for("enroll_resident", resident_pk=resident_pk))

    try:
        ev = ensure_active_event(create=False, barangay_id=brgy_id)
        if ev:
            refresh_event_totals(ev["id"], brgy_id)
    except Exception:
        pass

    return redirect(request.referrer or url_for("residents"))


@app.route("/residents/<int:resident_pk>/delete", methods=["POST"])
@login_required
def delete_resident(resident_pk):
    brgy_id = get_session_barangay_id()
    resident = db.query_one("SELECT * FROM residents WHERE id = %s AND barangay_id = %s", (resident_pk, brgy_id))
    if resident is None:
        flash("Resident not found.", "error")
        return redirect(url_for("residents"))

    try:
        folder = os.path.join(config.RESIDENT_PHOTO_FOLDER, str(brgy_id), resident["resident_id"])
        if os.path.exists(folder):
            shutil.rmtree(folder)
    except Exception:
        pass

    try:
        snap_folder = os.path.join(config.SNAPSHOT_FOLDER, str(brgy_id))
        if os.path.exists(snap_folder):
            for fn in os.listdir(snap_folder):
                if fn.startswith(resident["resident_id"] + "_"):
                    try:
                        os.remove(os.path.join(snap_folder, fn))
                    except Exception:
                        pass
    except Exception:
        pass

    db.execute("DELETE FROM face_encodings WHERE resident_id = %s", (resident_pk,))
    db.execute("DELETE FROM residents WHERE id = %s AND barangay_id = %s", (resident_pk, brgy_id))
    try:
        face_engine.registry.reload()
    except Exception:
        app.logger.exception("Could not reload the face registry")
    reset_camera_tracking(brgy_id)
    flash("{name} was removed from the registry.".format(name=resident["fullname"]), "info")
    return redirect(url_for("residents"))


@app.route("/api/checkin", methods=["POST"])
@login_required
def api_checkin():
    brgy_id = get_session_barangay_id()
    payload = request.get_json(silent=True) or request.form
    resident_id = payload.get("resident_id")
    if not resident_id:
        return jsonify({"ok": False, "error": "resident_id is required"}), 400

    resident = db.query_one("SELECT id FROM residents WHERE id = %s AND barangay_id = %s", (resident_id, brgy_id))
    if not resident:
        return jsonify({"ok": False, "error": "Resident not found"}), 404

    record_id, created = record_checkin(resident["id"], distance=None, method="MANUAL")
    if record_id is None:
        return jsonify({"ok": True, "created": False, "message": "This resident is already marked as SAFE."})
    return jsonify({"ok": True, "record_id": record_id, "created": created})


@app.route("/api/search")
@login_required
def api_search():
    brgy_id = get_session_barangay_id()
    term = (request.args.get("q") or "").strip()
    if len(term) < 2 or not brgy_id:
        return jsonify([])
    rows = db.query_all(
        "SELECT id, resident_id, fullname, family_name, status FROM residents "
        "WHERE barangay_id = %s AND (fullname LIKE %s OR resident_id LIKE %s OR family_name LIKE %s) "
        "ORDER BY fullname LIMIT 15",
        (brgy_id, "%{0}%".format(term), "%{0}%".format(term), "%{0}%".format(term))
    )
    return jsonify(rows)


@app.route("/snapshot/<path:filename>")
@login_required
def snapshot(filename):
    brgy_id = get_session_barangay_id()
    # basename() makes path traversal impossible; only the file name is used.
    safe_name = os.path.basename(filename.replace("\\", "/"))
    if not safe_name:
        return jsonify({"error": "not found"}), 404

    candidates = []
    if brgy_id:
        candidates.append(os.path.join(config.SNAPSHOT_FOLDER, str(brgy_id), safe_name))
    # Legacy snapshots saved directly in uploads/snapshots/.
    candidates.append(os.path.join(config.SNAPSHOT_FOLDER, safe_name))

    for path in candidates:
        if os.path.isfile(path):
            return send_file(path, mimetype="image/jpeg")
    return jsonify({"error": "not found"}), 404


# =====================================================================
# LIVE MONITORING
# =====================================================================


@app.route("/monitoring")
@login_required
def monitoring():
    brgy_id = get_session_barangay_id()
    return render_template(
        "monitoring.html",
        title="Live Monitoring",
        tolerance=float(db.load_settings().get("face_tolerance", config.FACE_MATCH_TOLERANCE)),
        barangay_id=brgy_id,
        browser_frame_interval_ms=config.BROWSER_CAMERA_CAPTURE_MS,
    )


@app.route("/video_feed")
@login_required
def video_feed():
    brgy_id = get_session_barangay_id()
    if not brgy_id:
        return Response(status=403)
    cam = camera_service.get_camera(brgy_id)
    if cam is None or cam.is_stop_requested() or not cam.is_running():
        return Response(status=503)

    def generate():
        last_id = -1
        while cam.is_running() and not cam.is_stop_requested():
            frame = cam.wait_for_frame(last_id, timeout=1.0)
            if frame is None:
                continue
            last_id, jpeg = frame
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"

    return Response(
        generate(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache", "X-Accel-Buffering": "no"},
    )


def offline_status(barangay_id, message, state="offline", mode="server"):
    registry_size = 0
    if barangay_id:
        try:
            registry_size = face_engine.registry.resident_count_for(barangay_id)
        except Exception:
            pass
    return {
        "camera": state,
        "mode": mode,
        "camera_index": None,
        "barangay_id": barangay_id,
        "frames": 0,
        "fps": 0,
        "faces": 0,
        "known_faces": 0,
        "registry_size": registry_size,
        "running": False,
        "message": message,
    }


def _with_barangay_name(status, barangay_id):
    try:
        brgy = db.get_barangay(barangay_id)
        if brgy:
            status["barangay_name"] = brgy.get("name")
    except Exception:
        pass
    return status


@app.route("/api/monitor/status")
@login_required
def api_monitor_status():
    brgy_id = get_session_barangay_id()
    if not brgy_id:
        return jsonify(offline_status(None, "No barangay assigned", state="stopped"))
    user = current_user() or {}
    source = (request.args.get("source") or "").strip().lower()

    # The monitoring page asks for its selected source explicitly.  Without a
    # source, prefer an active browser session for this user, then the local
    # server camera (keeps older clients and the kiosk mode working).
    if source in ("", "browser") and user.get("id"):
        remote = browser_camera_service.get_status(brgy_id, user["id"])
        if remote is not None:
            return jsonify(_with_barangay_name(remote, brgy_id))
        if source == "browser":
            return jsonify(offline_status(
                brgy_id, "Browser camera is closed.", state="stopped", mode="browser"
            ))

    cam = camera_service.get_camera(brgy_id)
    if cam is None:
        # The camera is opened manually from the monitoring page.
        return jsonify(offline_status(
            brgy_id, "Camera is closed.", state="stopped", mode="server"
        ))
    return jsonify(_with_barangay_name(cam.get_status(), brgy_id))


@app.route("/api/camera/<action>", methods=["POST"])
@login_required
def api_camera_control(action):
    if action not in ("start", "stop"):
        return jsonify({"ok": False, "error": "Unknown camera action."}), 404

    brgy_id = get_session_barangay_id()
    if not brgy_id:
        return jsonify({"ok": False, "error": "No barangay assigned."}), 400

    try:
        if action == "start":
            cam = camera_service.start_camera(brgy_id)
        else:
            cam = camera_service.stop_camera(brgy_id)
    except Exception:
        app.logger.exception("Could not %s the camera", action)
        return jsonify({"ok": False, "error": "Could not {0} the camera.".format(action)}), 500

    status = cam.get_status() if cam is not None else offline_status(
        brgy_id, "Camera is closed.", state="stopped"
    )
    username = (current_user() or {}).get("username") or "unknown"
    camera_service.log_event(
        "Camera {0} manually by {1}".format(
            "opened" if action == "start" else "closed", username
        ),
        barangay_id=brgy_id,
    )
    status["ok"] = True
    return jsonify(status)


@app.route("/api/browser-camera/start", methods=["POST"])
@login_required
def api_browser_camera_start():
    brgy_id = get_session_barangay_id()
    user = current_user() or {}
    if not brgy_id or not user.get("id"):
        return jsonify({"ok": False, "error": "No barangay assigned."}), 400

    payload = request.get_json(silent=True) or {}
    label = str(payload.get("label") or "").strip()[:120]
    try:
        session = browser_camera_service.start_session(
            brgy_id, user["id"], user.get("username")
        )
    except Exception:
        app.logger.exception("Could not start a browser camera session")
        return jsonify({"ok": False, "error": "Could not start the browser camera."}), 500

    if session is None:
        return jsonify({"ok": False, "error": "Could not start the browser camera."}), 500

    camera_service.log_event(
        "Browser camera opened by {0}{1}".format(
            user.get("username") or "unknown",
            " using {0}".format(label) if label else "",
        ),
        barangay_id=brgy_id,
    )
    status = session.get_status()
    status["ok"] = True
    return jsonify(status)


@app.route("/api/browser-camera/frame", methods=["POST"])
@login_required
def api_browser_camera_frame():
    brgy_id = get_session_barangay_id()
    user = current_user() or {}
    if not brgy_id or not user.get("id"):
        return jsonify({"ok": False, "error": "No barangay assigned."}), 400

    jpeg_bytes = request.get_data(cache=False)
    if not jpeg_bytes:
        return jsonify({"ok": False, "error": "Empty camera frame."}), 400
    if len(jpeg_bytes) > config.BROWSER_CAMERA_MAX_FRAME_BYTES:
        return jsonify({"ok": False, "error": "Camera frame is too large."}), 413
    if not jpeg_bytes.startswith(b"\xff\xd8"):
        return jsonify({"ok": False, "error": "Camera frame must be a JPEG image."}), 400

    try:
        result = browser_camera_service.process_frame(
            brgy_id, user["id"], jpeg_bytes
        )
    except Exception:
        app.logger.exception("Browser camera frame processing failed")
        return jsonify({"ok": False, "error": "Could not process the camera frame."}), 500

    if result is None:
        return jsonify({
            "ok": False,
            "error": "Browser camera session is not open. Click Open Camera again.",
        }), 409
    if result.get("ok") is False:
        return jsonify(result), 400
    return jsonify(result)


@app.route("/api/browser-camera/stop", methods=["POST"])
@login_required
def api_browser_camera_stop():
    brgy_id = get_session_barangay_id()
    user = current_user() or {}
    if not brgy_id or not user.get("id"):
        return jsonify({"ok": False, "error": "No barangay assigned."}), 400

    browser_camera_service.stop_session(brgy_id, user["id"])
    camera_service.log_event(
        "Browser camera closed by {0}".format(user.get("username") or "unknown"),
        barangay_id=brgy_id,
    )
    return jsonify({
        "ok": True,
        "running": False,
        "camera": "stopped",
        "mode": "browser",
        "message": "Browser camera is closed.",
    })


@app.route("/api/events")
@login_required
def api_events():
    brgy_id = get_session_barangay_id()
    if not brgy_id:
        return jsonify({"events": [], "stats": {"total": 0, "safe": 0}})
    events = []
    cam = camera_service.get_camera(brgy_id)
    if cam:
        events.extend(cam.get_events(limit=20))
    events.extend(browser_camera_service.get_events(brgy_id, limit=20))
    events.sort(key=lambda event: event.get("time", 0), reverse=True)
    return jsonify({
        "events": events[:20],
        "stats": {
            "total": db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s", (brgy_id,), default=0),
            "safe": db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s AND status = 'SAFE'", (brgy_id,), default=0),
        },
    })


# =====================================================================
# RECORDS & REPORTS
# =====================================================================


@app.route("/records")
@login_required
def records():
    brgy_id = get_session_barangay_id()
    event_id = request.args.get("event") or ""
    method = request.args.get("method") or ""
    search = (request.args.get("q") or "").strip()

    sql = "SELECT er.*, r.resident_id AS code FROM evacuation_records er LEFT JOIN residents r ON r.id = er.resident_id WHERE er.barangay_id = %s "
    params = [brgy_id]

    if event_id:
        sql += "AND er.event_id = %s "
        params.append(event_id)
    if method:
        sql += "AND er.method = %s "
        params.append(method)
    if search:
        sql += "AND (er.fullname LIKE %s OR er.resident_code LIKE %s) "
        params += ["%{0}%".format(search)] * 2

    sql += "ORDER BY er.checkin_time DESC, er.id DESC LIMIT 500"

    rows = db.query_all(sql, params)
    events = db.query_all("SELECT * FROM evacuation_events WHERE barangay_id = %s ORDER BY id DESC", (brgy_id,))

    selected_event = None
    event_record_count = 0
    if event_id:
        selected_event = db.query_one(
            "SELECT * FROM evacuation_events WHERE id = %s AND barangay_id = %s",
            (event_id, brgy_id),
        )
        if selected_event:
            event_record_count = db.query_value(
                "SELECT COUNT(*) FROM evacuation_records WHERE barangay_id = %s AND event_id = %s",
                (brgy_id, selected_event["id"]),
                default=0,
            )

    return render_template(
        "records.html",
        title="Evacuation Records",
        rows=rows,
        events=events,
        event_id=event_id,
        method=method,
        search=search,
        selected_event=selected_event,
        event_record_count=event_record_count,
    )


def _records_redirect_url():
    """Return to the records page while keeping the current filters."""
    return url_for(
        "records",
        event=(request.form.get("event") or "").strip() or None,
        method=(request.form.get("method") or "").strip() or None,
        q=(request.form.get("q") or "").strip() or None,
    )


@app.route("/records/<int:record_pk>/delete", methods=["POST"])
@login_required
@superadmin_required
def delete_evacuation_record(record_pk):
    brgy_id = get_session_barangay_id()
    if not brgy_id:
        flash("Choose a barangay workspace first.", "error")
        return redirect(url_for("superadmin_dashboard"))

    record = db.query_one(
        "SELECT * FROM evacuation_records WHERE id = %s AND barangay_id = %s",
        (record_pk, brgy_id),
    )
    if record is None:
        flash("Evacuation record not found.", "error")
        return redirect(_records_redirect_url())

    active_event = ensure_active_event(create=False, barangay_id=brgy_id)
    resident_reset = False

    try:
        with db.connection() as conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                "SELECT * FROM evacuation_records "
                "WHERE id = %s AND barangay_id = %s FOR UPDATE",
                (record_pk, brgy_id),
            )
            locked = cursor.fetchone()
            if locked is None:
                cursor.close()
                flash("Evacuation record not found.", "error")
                return redirect(_records_redirect_url())

            cursor.execute(
                "DELETE FROM evacuation_records WHERE id = %s AND barangay_id = %s",
                (record_pk, brgy_id),
            )

            if (
                locked.get("resident_id")
                and active_event
                and locked.get("event_id") == active_event["id"]
            ):
                cursor.execute(
                    "SELECT COUNT(*) AS total FROM evacuation_records "
                    "WHERE barangay_id = %s AND event_id = %s AND resident_id = %s",
                    (brgy_id, active_event["id"], locked["resident_id"]),
                )
                remaining = cursor.fetchone()["total"]
                if remaining == 0:
                    cursor.execute(
                        "UPDATE residents SET status = 'NOT EVACUATED', last_seen_at = NULL "
                        "WHERE id = %s AND barangay_id = %s AND status = 'SAFE'",
                        (locked["resident_id"], brgy_id),
                    )
                    resident_reset = cursor.rowcount > 0
            cursor.close()
    except Exception:
        app.logger.exception("Could not delete evacuation record %s", record_pk)
        flash("The evacuation record could not be deleted.", "error")
        return redirect(_records_redirect_url())

    if resident_reset:
        reset_camera_tracking(brgy_id)
    if active_event:
        try:
            refresh_event_totals(active_event["id"], brgy_id)
        except Exception:
            app.logger.exception("Could not refresh event totals after record deletion")

    user = current_user()
    app.logger.info(
        "Deleted evacuation record id=%s barangay=%s event=%s resident=%s by=%s",
        record_pk,
        brgy_id,
        record.get("event_id"),
        record.get("resident_code") or record.get("fullname"),
        user.get("username") if user else "unknown",
    )
    flash("Evacuation record deleted.", "info")
    return redirect(_records_redirect_url())


@app.route("/records/events/<int:event_pk>/delete", methods=["POST"])
@login_required
@superadmin_required
def delete_evacuation_event(event_pk):
    brgy_id = get_session_barangay_id()
    if not brgy_id:
        flash("Choose a barangay workspace first.", "error")
        return redirect(url_for("superadmin_dashboard"))

    event = db.query_one(
        "SELECT * FROM evacuation_events WHERE id = %s AND barangay_id = %s",
        (event_pk, brgy_id),
    )
    if event is None:
        flash("Evacuation event not found.", "error")
        return redirect(url_for("records"))

    was_active = (event.get("status") or "").upper() == "ACTIVE"
    deleted_records = 0

    try:
        with db.connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT DISTINCT resident_id FROM evacuation_records "
                "WHERE barangay_id = %s AND event_id = %s AND resident_id IS NOT NULL",
                (brgy_id, event_pk),
            )
            affected_residents = [row[0] for row in cursor.fetchall()]

            cursor.execute(
                "DELETE FROM evacuation_records WHERE barangay_id = %s AND event_id = %s",
                (brgy_id, event_pk),
            )
            deleted_records = cursor.rowcount

            cursor.execute(
                "DELETE FROM evacuation_events WHERE id = %s AND barangay_id = %s",
                (event_pk, brgy_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("The event disappeared during deletion")

            if was_active:
                cursor.execute(
                    "SELECT COUNT(*) FROM evacuation_events "
                    "WHERE barangay_id = %s AND status = 'ACTIVE'",
                    (brgy_id,),
                )
                other_active = cursor.fetchone()[0]
                if other_active == 0:
                    cursor.execute(
                        "UPDATE residents SET status = 'NOT EVACUATED', last_seen_at = NULL "
                        "WHERE barangay_id = %s",
                        (brgy_id,),
                    )
                else:
                    for resident_id in affected_residents:
                        cursor.execute(
                            "SELECT COUNT(*) FROM evacuation_records er "
                            "JOIN evacuation_events ev ON ev.id = er.event_id "
                            "WHERE er.barangay_id = %s AND er.resident_id = %s "
                            "AND ev.status = 'ACTIVE'",
                            (brgy_id, resident_id),
                        )
                        if cursor.fetchone()[0] == 0:
                            cursor.execute(
                                "UPDATE residents SET status = 'NOT EVACUATED', last_seen_at = NULL "
                                "WHERE id = %s AND barangay_id = %s AND status = 'SAFE'",
                                (resident_id, brgy_id),
                            )
            cursor.close()
    except Exception:
        app.logger.exception("Could not delete evacuation event %s", event_pk)
        flash("The evacuation event could not be deleted.", "error")
        return redirect(url_for("records", event=event_pk))

    if was_active:
        reset_camera_session(brgy_id)

    remaining_active = ensure_active_event(create=False, barangay_id=brgy_id)
    if remaining_active:
        try:
            refresh_event_totals(remaining_active["id"], brgy_id)
        except Exception:
            app.logger.exception("Could not refresh event totals after event deletion")

    user = current_user()
    app.logger.info(
        "Deleted evacuation event id=%s name=%s barangay=%s records=%s by=%s",
        event_pk,
        event.get("event_name"),
        brgy_id,
        deleted_records,
        user.get("username") if user else "unknown",
    )
    flash(
        'Event "{name}" and {count} record(s) were deleted.'.format(
            name=event.get("event_name") or event_pk,
            count=deleted_records,
        ),
        "info",
    )
    return redirect(url_for("records"))


@app.route("/records/export.csv")
@login_required
def export_records():
    brgy_id = get_session_barangay_id()
    rows = db.query_all(
        "SELECT er.checkin_time, er.resident_code, er.fullname, er.family_name, er.method, er.confidence, er.status, ev.event_name "
        "FROM evacuation_records er LEFT JOIN evacuation_events ev ON ev.id = er.event_id "
        "WHERE er.barangay_id = %s "
        "ORDER BY er.checkin_time DESC",
        (brgy_id,)
    )

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Check-in time", "Resident ID", "Full name", "Family", "Method", "Face distance", "Status", "Event"])
    for row in rows:
        writer.writerow([row["checkin_time"], row["resident_code"], row["fullname"], row["family_name"], row["method"], row["confidence"], row["status"], row["event_name"]])

    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    return Response(
        buffer.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=evacuation_records_{0}.csv".format(stamp)}
    )


@app.route("/reports")
@login_required
def reports():
    brgy_id = get_session_barangay_id()
    total = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s", (brgy_id,), default=0)
    safe = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s AND status = 'SAFE'", (brgy_id,), default=0)
    awaiting = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s AND status = 'NOT EVACUATED'", (brgy_id,), default=0)
    missing = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s AND status = 'MISSING'", (brgy_id,), default=0)

    by_family = db.query_all(
        "SELECT COALESCE(family_name, 'Unassigned') AS family_name, COUNT(*) AS members, SUM(CASE WHEN status = 'SAFE' THEN 1 ELSE 0 END) AS safe_members "
        "FROM residents WHERE barangay_id = %s GROUP BY family_name ORDER BY family_name",
        (brgy_id,)
    )

    not_safe = db.query_all(
        "SELECT resident_id, fullname, age, gender, family_name, address, contact, status FROM residents WHERE barangay_id = %s AND status <> 'SAFE' ORDER BY family_name, fullname",
        (brgy_id,)
    )

    method_counts = db.query_all(
        "SELECT method, COUNT(*) AS total FROM evacuation_records WHERE barangay_id = %s GROUP BY method",
        (brgy_id,)
    )

    timeline = db.query_all(
        "SELECT DATE(checkin_time) AS day, COUNT(*) AS total FROM evacuation_records WHERE barangay_id = %s GROUP BY DATE(checkin_time) ORDER BY day DESC LIMIT 14",
        (brgy_id,)
    )

    return render_template(
        "reports.html", title="Reports",
        totals={"total": total, "safe": safe, "awaiting": awaiting, "missing": missing},
        by_family=by_family, not_safe=not_safe,
        method_counts=method_counts, timeline=timeline
    )


# =====================================================================
# EVENTS / SETTINGS
# =====================================================================


@app.route("/events/new", methods=["POST"])
@login_required
def new_event():
    brgy_id = get_session_barangay_id()
    if not brgy_id:
        flash("No barangay assigned.", "error")
        return redirect(url_for("dashboard"))

    current = ensure_active_event(create=False, barangay_id=brgy_id)

    name = (request.form.get("event_name") or "").strip() or "Evacuation Event {date}".format(date=datetime.now().strftime("%b %d, %Y %H:%M"))

    total = db.query_value("SELECT COUNT(*) FROM residents WHERE barangay_id = %s", (brgy_id,), default=0)

    # Close the old event, open the new one and reset the residents in a single
    # transaction so a failure can never leave the drill in a half-reset state.
    try:
        with db.connection() as conn:
            cursor = conn.cursor()
            if current:
                cursor.execute(
                    "UPDATE evacuation_events SET status = 'CLOSED', ended_at = NOW() "
                    "WHERE id = %s AND barangay_id = %s",
                    (current["id"], brgy_id),
                )
            cursor.execute(
                "INSERT INTO evacuation_events (barangay_id, event_name, status, total_registered) "
                "VALUES (%s, %s, 'ACTIVE', %s)",
                (brgy_id, name, total),
            )
            cursor.execute(
                "UPDATE residents SET status = 'NOT EVACUATED', last_seen_at = NULL WHERE barangay_id = %s",
                (brgy_id,),
            )
            cursor.close()
    except Exception:
        app.logger.exception("Could not start a new evacuation event")
        flash("The new evacuation event could not be started.", "error")
        return redirect(url_for("dashboard"))

    reset_camera_session(brgy_id)
    flash("New evacuation event started: {name}".format(name=name), "success")
    return redirect(url_for("dashboard"))


@app.route("/events/disaster", methods=["POST"])
@login_required
@superadmin_required
def update_event_disaster():
    brgy_id = get_session_barangay_id()
    if not brgy_id:
        flash("Choose a barangay workspace first.", "error")
        return redirect(url_for("dashboard"))

    event = ensure_active_event(create=False, barangay_id=brgy_id)
    if not event:
        flash("There is no active event to update.", "error")
        return redirect(url_for("dashboard"))

    disaster_type = (request.form.get("disaster_type") or "").strip()[:120]
    db.execute(
        "UPDATE evacuation_events SET disaster_type = %s "
        "WHERE id = %s AND barangay_id = %s",
        (disaster_type or None, event["id"], brgy_id),
    )
    flash(
        "Disaster event updated: {0}".format(disaster_type or "Not set"),
        "success",
    )
    return redirect(url_for("dashboard"))


@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings_page():
    brgy_id = get_session_barangay_id()
    if request.method == "POST":
        try:
            values = {
                "barangay_name": (request.form.get("barangay_name") or "").strip(),
                "evacuation_center": (request.form.get("evacuation_center") or "").strip(),
                "detection_model": request.form.get("detection_model") or db.load_settings().get("detection_model", "yunet-sface"),
                "face_tolerance": float(request.form.get("face_tolerance") or 0.5),
                "consecutive_frames": int(request.form.get("consecutive_frames") or 3),
                "camera_index": int(request.form.get("camera_index") or 0),
                "camera_mirror": bool(request.form.get("camera_mirror")),
            }
            # clamp
            if values["face_tolerance"] < 0.25: values["face_tolerance"] = 0.25
            if values["face_tolerance"] > 0.65: values["face_tolerance"] = 0.65
            if values["consecutive_frames"] < 1: values["consecutive_frames"] = 1
            if values["consecutive_frames"] > 10: values["consecutive_frames"] = 10
            db.save_settings(values)
            if brgy_id:
                try:
                    db.execute("UPDATE barangays SET name=%s, evacuation_center=%s, camera_index=%s WHERE id=%s",
                               (values["barangay_name"], values["evacuation_center"], values["camera_index"], brgy_id))
                except Exception:
                    app.logger.exception("Could not update the barangay record")
            flash("Settings saved.", "success")
        except Exception:
            app.logger.exception("Could not save the settings")
            flash("Invalid settings values.", "error")
        return redirect(url_for("settings_page"))

    settings = db.load_settings()
    try:
        if brgy_id:
            brgy = db.get_barangay(brgy_id)
            if brgy:
                settings["barangay_name"] = brgy.get("name") or settings.get("barangay_name")
                settings["evacuation_center"] = brgy.get("evacuation_center") or settings.get("evacuation_center")
                if brgy.get("camera_index") is not None:
                    settings["camera_index"] = brgy.get("camera_index")
    except Exception:
        pass

    return render_template("settings.html", title="Settings", settings=settings)


# =====================================================================
# ERROR HANDLERS
# =====================================================================


@app.errorhandler(404)
def not_found(error):
    return render_template("error.html", title="Not Found", message="The page you requested does not exist."), 404


@app.errorhandler(413)
def payload_too_large(error):
    if request.path.startswith("/api/") or request.path.endswith("/photos"):
        return jsonify({"ok": False, "error": "The uploaded file is too large (maximum 12 MB)."}), 413
    return render_template("error.html", title="File Too Large", message="The file you uploaded is too large (maximum 12 MB)."), 413


@app.errorhandler(500)
def server_error(error):
    app.logger.error("Unhandled server error: %s", error)
    if request.path.startswith("/api/") or request.path.endswith("/photos"):
        return jsonify({"ok": False, "error": "Server error."}), 500
    return render_template("error.html", title="Server Error", message="Something went wrong on the server."), 500


# =====================================================================
# START-UP
# =====================================================================


def bootstrap():
    print("=" * 60)
    print(" BARANGAY MONITORING SYSTEM")
    print("=" * 60)

    try:
        db.create_database_if_missing()
        loaded = face_engine.registry.reload()
        print("[startup] {n} resident(s) loaded into the face registry.".format(n=loaded))
    except Exception as exc:
        print("[startup] database not ready:", exc)
        print("         -> run: python setup_db.py")

    try:
        face_engine.warm_up()
        print("[startup] face engine ready ({0})".format(config.DETECTION_ENGINE_LABEL))
    except Exception as exc:
        print("[startup] face engine not ready:", exc)

    print("[startup] cameras stay closed until opened from Live Monitoring.")

    print("[startup] ready on http://{0}:{1}".format(config.APP_HOST, config.APP_PORT))


if __name__ == "__main__":
    bootstrap()
    app.run(host=config.APP_HOST, port=config.APP_PORT, debug=config.APP_DEBUG, threaded=True)
