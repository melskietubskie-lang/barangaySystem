"""
Browser camera sessions.

The local kiosk mode opens a camera with OpenCV on the server PC.  This
module handles the other mode: an authenticated user's browser captures
frames from that user's own laptop/USB camera and posts them to the server.
Recognition still happens on the server, using the same face engine and the
same per-barangay registry as the local camera.
"""

import threading
import time
import traceback
from collections import deque

import cv2

import config
import db
import face_engine


MAX_CANDIDATE_AGE_FRAMES = 60


class BrowserCameraSession:
    """Recognition state for one signed-in user's browser camera."""

    def __init__(self, barangay_id, user_id, username):
        self.barangay_id = barangay_id
        self.user_id = user_id
        self.username = username

        self._lock = threading.RLock()
        self._candidates = {}
        self._cooldown = {}
        self._events = deque(maxlen=60)
        self._last_confirm = None
        self._frame_index = 0
        self._face_cache = []
        self._frame_times = deque(maxlen=20)
        self._frames = 0
        self._started_at = time.time()
        self._last_activity = self._started_at
        self._closed = False
        self._status = {
            "camera": "starting",
            "mode": "browser",
            "camera_index": None,
            "barangay_id": barangay_id,
            "frames": 0,
            "fps": 0,
            "faces": 0,
            "known_faces": 0,
            "message": "Waiting for the browser camera...",
            "running": True,
        }

        # Set by app.py.  Called as on_confirmed(info, distance, jpeg_bytes).
        self.on_confirmed = None

    # ------------------------------------------------------------- lifecycle
    def touch(self):
        with self._lock:
            self._last_activity = time.time()

    def mark_started(self):
        with self._lock:
            self._closed = False
            self._frames = 0
            self._frame_index = 0
            self._frame_times.clear()
            self._face_cache.clear()
            self._last_activity = time.time()
            self._status.update({
                "camera": "starting",
                "frames": 0,
                "fps": 0,
                "faces": 0,
                "known_faces": 0,
                "message": "Waiting for the browser camera...",
                "running": True,
            })

    def is_idle(self, max_idle_seconds):
        with self._lock:
            return (time.time() - self._last_activity) > max_idle_seconds

    def close(self):
        with self._lock:
            self._closed = True
            self._candidates.clear()
            self._cooldown.clear()
            self._face_cache.clear()
            self._status.update({
                "camera": "stopped",
                "frames": 0,
                "fps": 0,
                "faces": 0,
                "known_faces": 0,
                "message": "Browser camera is closed.",
                "running": False,
            })

    def reset_tracking(self):
        with self._lock:
            self._candidates.clear()
            self._cooldown.clear()

    def reset_session(self):
        """Clear tracking and the live feed when a new evacuation event starts."""
        with self._lock:
            self._candidates.clear()
            self._cooldown.clear()
            self._events.clear()
            self._last_confirm = None

    # ---------------------------------------------------------------- status
    def get_status(self):
        with self._lock:
            status = dict(self._status)
            status["running"] = not self._closed
            status["frames"] = self._frames
            status["faces"] = self._status.get("faces", 0)
            status["known_faces"] = self._status.get("known_faces", 0)
            status["mode"] = "browser"
            status["user_id"] = self.user_id
        try:
            status["registry_size"] = face_engine.registry.resident_count_for(self.barangay_id)
        except Exception:
            status["registry_size"] = 0
        return status

    def get_events(self, limit=15):
        with self._lock:
            return list(self._events)[:limit]

    def get_last_confirmation(self):
        with self._lock:
            return self._last_confirm

    # --------------------------------------------------------------- frames
    def process_frame(self, jpeg_bytes, mirror=False):
        """Recognise one JPEG frame from the browser and return display data."""
        if not jpeg_bytes:
            return {"ok": False, "error": "Empty camera frame."}

        with self._lock:
            if self._closed:
                return {"ok": False, "error": "Browser camera session is closed."}

        frame = face_engine.decode_image_bytes(jpeg_bytes)
        if frame is None:
            return {"ok": False, "error": "The camera frame is not a valid image."}

        if mirror:
            frame = cv2.flip(frame, 1)

        with self._lock:
            if self._closed:
                return {"ok": False, "error": "Browser camera session is closed."}
            self.touch()
            self._frame_index += 1
            frame_number = self._frame_index

            try:
                settings = db.load_settings()
            except Exception:
                settings = {}
            tolerance = float(settings.get("face_tolerance", config.FACE_MATCH_TOLERANCE))
            required = max(
                1,
                int(settings.get("consecutive_frames", config.CONSECUTIVE_FRAMES_REQUIRED)),
            )

            try:
                faces = face_engine.encode_faces(frame, cache=self._face_cache)
            except Exception:
                traceback.print_exc()
                return {"ok": False, "error": "Face recognition failed for this frame."}

            boxes = []
            known_count = 0
            seen_codes = set()

            for location, encoding in faces:
                top, right, bottom, left = (int(value) for value in location)
                match = face_engine.registry.match(
                    encoding,
                    tolerance=tolerance,
                    barangay_id=self.barangay_id,
                )

                if match:
                    info, distance = match
                    known_count += 1
                    seen_codes.add(info["code"])
                    confirmed = self._track_candidate(
                        info, distance, required, frame_number, jpeg_bytes
                    )
                    boxes.append({
                        "left": left,
                        "top": top,
                        "right": right,
                        "bottom": bottom,
                        "known": True,
                        "recorded": bool(confirmed),
                        "code": info.get("code"),
                        "fullname": info.get("fullname"),
                        "distance": round(float(distance), 4),
                        "label": "{name} ({distance:.2f})".format(
                            name=info.get("fullname") or "Resident",
                            distance=distance,
                        ),
                    })
                else:
                    boxes.append({
                        "left": left,
                        "top": top,
                        "right": right,
                        "bottom": bottom,
                        "known": False,
                        "recorded": False,
                        "label": "UNKNOWN",
                    })

            self._prune_candidates(seen_codes, frame_number)

            now = time.time()
            self._frames += 1
            self._last_activity = now
            self._frame_times.append(now)
            fps = 0
            if len(self._frame_times) > 1:
                span = self._frame_times[-1] - self._frame_times[0]
                if span > 0:
                    fps = round((len(self._frame_times) - 1) / span, 1)

            self._status.update({
                "camera": "online",
                "frames": self._frames,
                "fps": fps,
                "faces": len(faces),
                "known_faces": known_count,
                "message": "Browser camera is live.",
                "running": True,
            })

            return {
                "ok": True,
                "faces": len(faces),
                "known_faces": known_count,
                "boxes": boxes,
                "status": self.get_status(),
            }

    def _track_candidate(self, info, distance, required, frame_number, jpeg_bytes):
        now = time.time()
        code = info["code"]

        candidate = self._candidates.get(code)

        # A resident may be detected twice in one frame (two boxes); only count
        # one hit per frame.
        if candidate is not None and candidate["frame"] == frame_number:
            return False

        if candidate is None or (frame_number - candidate["frame"]) > config.MAX_FRAME_GAP:
            candidate = {
                "count": 0,
                "seen": now,
                "frame": frame_number,
                "first_seen": now,
            }
            self._candidates[code] = candidate

        candidate["count"] += 1
        candidate["seen"] = now
        candidate["frame"] = frame_number

        if candidate["count"] < required:
            return False
        if (now - candidate["first_seen"]) < config.MIN_CONFIRM_SECONDS:
            return False

        candidate["count"] = 0

        last = self._cooldown.get(code, 0)
        if (now - last) < config.SAFE_COOLDOWN_SECONDS:
            return False

        self._cooldown[code] = now
        return self._confirm(info, distance, jpeg_bytes)

    def _prune_candidates(self, seen_codes, frame_number):
        now = time.time()
        for code in list(self._candidates.keys()):
            if code in seen_codes:
                continue
            candidate = self._candidates[code]
            too_old = (frame_number - candidate["frame"]) > MAX_CANDIDATE_AGE_FRAMES
            timed_out = (now - candidate["seen"]) > config.MATCH_WINDOW_SECONDS
            if too_old or timed_out:
                del self._candidates[code]

    def _confirm(self, info, distance, jpeg_bytes):
        """Log a confirmed check-in through the shared application callback."""
        event = {
            "code": info["code"],
            "fullname": info["fullname"],
            "family_name": info.get("family_name"),
            "barangay_id": info.get("barangay_id"),
            "distance": round(float(distance), 4),
            "time": time.time(),
        }

        recorded = True
        if self.on_confirmed:
            try:
                result = self.on_confirmed(info, distance, jpeg_bytes)
                if result is False:
                    recorded = False
            except Exception:
                recorded = False
                with self._lock:
                    self._cooldown.pop(info["code"], None)
                print("[browser-camera:{}] confirmation callback failed:".format(self.barangay_id))
                traceback.print_exc()

        if recorded:
            with self._lock:
                self._events.appendleft(event)
                self._last_confirm = event
        return recorded


class BrowserCameraManager:
    """Keep one browser camera session per barangay/user pair."""

    def __init__(self):
        self._lock = threading.RLock()
        self._sessions = {}
        self.on_confirmed = None

    def _key(self, barangay_id, user_id):
        try:
            return (int(barangay_id), int(user_id))
        except (TypeError, ValueError):
            return None

    def _prune_idle(self):
        max_idle = max(30, int(getattr(config, "BROWSER_CAMERA_IDLE_SECONDS", 300)))
        with self._lock:
            stale = [
                key for key, session in self._sessions.items()
                if session.is_idle(max_idle)
            ]
            for key in stale:
                session = self._sessions.pop(key, None)
                if session is not None:
                    session.close()

    def start_session(self, barangay_id, user_id, username=None):
        if not barangay_id or not user_id:
            return None
        self._prune_idle()
        key = self._key(barangay_id, user_id)
        if key is None:
            return None

        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                session = BrowserCameraSession(barangay_id, user_id, username)
                self._sessions[key] = session
            else:
                session.reset_session()
            session.on_confirmed = self.on_confirmed
            session.mark_started()
            return session

    def stop_session(self, barangay_id, user_id):
        key = self._key(barangay_id, user_id)
        if key is None:
            return None
        with self._lock:
            session = self._sessions.pop(key, None)
        if session is not None:
            session.close()
        return session

    def get_session(self, barangay_id, user_id):
        key = self._key(barangay_id, user_id)
        if key is None:
            return None
        with self._lock:
            session = self._sessions.get(key)
        if session is not None and session.is_idle(
            max(30, int(getattr(config, "BROWSER_CAMERA_IDLE_SECONDS", 300)))
        ):
            self.stop_session(barangay_id, user_id)
            return None
        return session

    def get_status(self, barangay_id, user_id):
        session = self.get_session(barangay_id, user_id)
        return session.get_status() if session is not None else None

    def process_frame(self, barangay_id, user_id, jpeg_bytes):
        self._prune_idle()
        session = self.get_session(barangay_id, user_id)
        if session is None:
            return None
        return session.process_frame(jpeg_bytes)

    def get_events(self, barangay_id, limit=20):
        self._prune_idle()
        with self._lock:
            sessions = [
                session for (brgy, _user), session in self._sessions.items()
                if brgy == barangay_id
            ]
        events = []
        for session in sessions:
            events.extend(session.get_events(limit=limit))
        events.sort(key=lambda event: event.get("time", 0), reverse=True)
        return events[:limit]

    def reset_tracking(self, barangay_id):
        with self._lock:
            sessions = [
                session for (brgy, _user), session in self._sessions.items()
                if brgy == barangay_id
            ]
        for session in sessions:
            session.reset_tracking()

    def reset_session(self, barangay_id):
        with self._lock:
            sessions = [
                session for (brgy, _user), session in self._sessions.items()
                if brgy == barangay_id
            ]
        for session in sessions:
            session.reset_session()

    def stop_barangay(self, barangay_id):
        """Close every browser camera session that belongs to a barangay."""
        try:
            brgy_id = int(barangay_id)
        except (TypeError, ValueError):
            return 0
        with self._lock:
            keys = [key for key in self._sessions if key[0] == brgy_id]
            sessions = [self._sessions.pop(key) for key in keys]
        for session in sessions:
            session.close()
        return len(sessions)


browser_camera_service = BrowserCameraManager()
