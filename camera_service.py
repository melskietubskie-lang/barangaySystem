"""
Camera service - multi-camera, multi-barangay support.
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


def _camera_backend():
    name = getattr(config, "CAMERA_BACKEND", "any")
    backends = {
        "dshow": getattr(cv2, "CAP_DSHOW", None),
        "msmf": getattr(cv2, "CAP_MSMF", None),
        "v4l2": getattr(cv2, "CAP_V4L2", None),
    }
    return backends.get(name) or cv2.CAP_ANY


class BarangayCamera:
    def __init__(self, barangay_id, camera_index):
        self.barangay_id = barangay_id
        self.camera_index = camera_index
        self._thread = None
        self._stop_event = threading.Event()
        self._lock = threading.RLock()

        self._latest_jpeg = None
        self._events = deque(maxlen=60)
        self._status = {
            "camera": "starting",
            "mode": "server",
            "camera_index": camera_index,
            "barangay_id": barangay_id,
            "frames": 0,
            "fps": 0,
            "faces": 0,
            "known_faces": 0,
            "message": "Camera is starting...",
        }

        self._candidates = {}
        self._cooldown = {}
        self._last_confirm = None
        self._frame_index = 0
        self._face_cache = []
        self._frame_times = deque(maxlen=20)
        self._frame_id = 0
        self._frame_event = threading.Event()
        self.on_confirmed = None

    def start(self):
        """Start (or restart) the capture thread. Returns False if already running."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._latest_jpeg = None
            self._frame_id = 0
            self._frame_event.clear()
            self._frame_times.clear()
            self._status.update({
                "camera": "starting",
                "camera_index": self.camera_index,
                "frames": 0,
                "fps": 0,
                "faces": 0,
                "known_faces": 0,
                "message": "Camera is starting...",
            })
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
            return True

    def stop(self, timeout=5.0):
        """Ask the capture thread to stop and wait for the webcam to be released."""
        with self._lock:
            thread = self._thread
            self._stop_event.set()
            # Drop the current picture immediately. The video feed must not keep
            # serving a stale frame while the worker is winding down.
            self._latest_jpeg = None
            self._frame_id = 0
            self._frame_event.set()
            if thread and thread.is_alive():
                self._status.update({
                    "camera": "stopping",
                    "message": "Camera is stopping...",
                })

        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)

        with self._lock:
            stopped = not (self._thread and self._thread.is_alive())
            if stopped:
                self._thread = None
                self._latest_jpeg = None
                self._frame_id = 0
                self._frame_times.clear()
                self._frame_event.clear()
                self._status.update({
                    "camera": "stopped",
                    "frames": 0,
                    "fps": 0,
                    "faces": 0,
                    "known_faces": 0,
                    "message": "Camera is closed.",
                })
            else:
                self._status.update({
                    "camera": "stopping",
                    "message": "Camera is stopping...",
                })
            return stopped

    def is_running(self):
        return bool(self._thread and self._thread.is_alive())

    def is_stop_requested(self):
        return self._stop_event.is_set()

    def get_latest_jpeg(self):
        with self._lock:
            return self._latest_jpeg

    def wait_for_frame(self, last_id=-1, timeout=1.0):
        self._frame_event.wait(timeout)
        with self._lock:
            self._frame_event.clear()
            if self._latest_jpeg is None or self._frame_id == last_id:
                return None
            return self._frame_id, self._latest_jpeg

    def get_status(self):
        with self._lock:
            status = dict(self._status)
        status["running"] = self.is_running()
        try:
            status["registry_size"] = face_engine.registry.resident_count_for(self.barangay_id)
        except Exception:
            status["registry_size"] = 0
        return status

    def get_events(self, limit=15):
        # _events is filled with appendleft(), so index 0 is the newest event.
        with self._lock:
            events = list(self._events)
        return events[:limit]

    def get_last_confirmation(self):
        with self._lock:
            return self._last_confirm

    def reset_tracking(self):
        """Forget pending matches/cooldowns, e.g. after a new drill starts."""
        with self._lock:
            self._candidates.clear()
            self._cooldown.clear()

    def reset_session(self):
        """Forget tracking and clear the live detection feed for a new event."""
        with self._lock:
            self._candidates.clear()
            self._cooldown.clear()
            self._events.clear()
            self._last_confirm = None

    def _open_camera(self, index):
        if self._stop_event.is_set():
            return None
        camera = cv2.VideoCapture(index, _camera_backend())
        if not camera.isOpened():
            camera.release()
            return None
        if self._stop_event.is_set():
            camera.release()
            return None

        try:
            camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            camera.set(cv2.CAP_PROP_FPS, 30)
            camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            camera.set(cv2.CAP_PROP_FRAME_WIDTH, config.CAMERA_WIDTH)
            camera.set(cv2.CAP_PROP_FRAME_HEIGHT, config.CAMERA_HEIGHT)
        except Exception:
            pass

        for _ in range(config.CAMERA_WARMUP_FRAMES):
            # A Close Camera request must not wait for the whole warm-up.
            if self._stop_event.is_set():
                camera.release()
                return None
            ok, _frame = camera.read()
            if not ok:
                camera.release()
                return None
        if self._stop_event.is_set():
            camera.release()
            return None
        return camera

    def _run(self):
        camera = None
        camera_index = self.camera_index
        last_retry = 0.0

        try:
            face_engine.warm_up()
        except Exception as exc:
            self._set_status(camera="offline", camera_index=camera_index, message=str(exc))
            return

        if self._stop_event.is_set():
            return

        while not self._stop_event.is_set():
            try:
                settings = db.load_settings()
            except Exception:
                settings = {}
            tolerance = float(settings.get("face_tolerance", config.FACE_MATCH_TOLERANCE))
            required = max(1, int(settings.get("consecutive_frames", config.CONSECUTIVE_FRAMES_REQUIRED)))
            mirror = bool(settings.get("camera_mirror", config.CAMERA_MIRROR))

            if camera is None:
                if time.time() - last_retry < 2:
                    self._stop_event.wait(0.2)
                    continue
                for idx in [camera_index, config.CAMERA_FALLBACK_INDEX]:
                    if self._stop_event.is_set():
                        break
                    try:
                        cand = self._open_camera(idx)
                    except Exception as exc:
                        print("[camera:{}] open error:".format(self.barangay_id), exc)
                        cand = None
                    if cand is not None:
                        camera = cand
                        camera_index = idx
                        self._set_status(camera="online", camera_index=idx, message="Camera is running.")
                        break
                if self._stop_event.is_set():
                    break
                if camera is None:
                    last_retry = time.time()
                    self._set_status(camera="offline", camera_index=self.camera_index, message="No camera found.")
                    self._stop_event.wait(1.0)
                    continue

            if self._stop_event.is_set():
                break

            try:
                ok, frame = camera.read()
            except Exception as exc:
                print("[camera:{}] read error:".format(self.barangay_id), exc)
                ok, frame = False, None
            if self._stop_event.is_set():
                break
            if not ok or frame is None:
                try:
                    camera.release()
                except Exception:
                    pass
                camera = None
                self._set_status(camera="offline", camera_index=camera_index, message="Camera frame lost - reconnecting...")
                continue

            try:
                processed = self._process_frame(frame, tolerance, required, mirror)
            except Exception as exc:
                print("[camera:{}] frame error:".format(self.barangay_id), exc)
                continue

            if self._stop_event.is_set():
                break

            self._publish(processed)

            now = time.time()
            with self._lock:
                self._status["frames"] += 1
                self._frame_times.append(now)
                if len(self._frame_times) > 1:
                    span = self._frame_times[-1] - self._frame_times[0]
                    if span > 0:
                        self._status["fps"] = round((len(self._frame_times) - 1) / span, 1)

        if camera is not None:
            try:
                camera.release()
            except Exception:
                pass
            camera = None

        # A manually closed camera must not keep showing the last frame.
        if self._stop_event.is_set():
            with self._lock:
                self._latest_jpeg = None
                self._frame_id = 0
                self._frame_times.clear()
                self._frame_event.clear()
                self._status.update({
                    "camera": "stopped",
                    "camera_index": camera_index,
                    "frames": 0,
                    "fps": 0,
                    "faces": 0,
                    "known_faces": 0,
                    "message": "Camera is closed.",
                })

    def _set_status(self, **kwargs):
        with self._lock:
            self._status.update(kwargs)

    def _publish(self, frame):
        try:
            ok, buffer = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        except Exception:
            return
        if ok:
            with self._lock:
                self._latest_jpeg = buffer.tobytes()
                self._frame_id += 1
            self._frame_event.set()

    def _process_frame(self, frame, tolerance, required, mirror):
        if mirror:
            frame = cv2.flip(frame, 1)

        with self._lock:
            self._frame_index += 1
            frame_number = self._frame_index

        faces = face_engine.encode_faces(frame, cache=self._face_cache)

        overlay = frame.copy()
        known_count = 0
        seen_codes = set()

        for location, encoding in faces:
            top, right, bottom, left = location
            match = face_engine.registry.match(
                encoding, tolerance=tolerance,
                barangay_id=self.barangay_id,
                preferred=self._active_candidate(),
                preferred_brgy=self.barangay_id,
            )

            if match:
                info, distance = match
                known_count += 1
                seen_codes.add(info["code"])
                confirmed = self._track_candidate(info, distance, required, frame_number)
                label = f"{info['fullname']}  ({distance:.2f})"
                color = (0, 200, 0)
                tag = "SAFE" if info.get("status") == "SAFE" else "MATCH"
                if confirmed:
                    tag = "SAFE - RECORDED"
                self._draw_box(overlay, left, top, right, bottom, color, label, tag)
            else:
                self._draw_box(overlay, left, top, right, bottom, (0, 0, 220), "UNKNOWN", None)

        self._prune_candidates(seen_codes, frame_number)

        height, width = overlay.shape[:2]
        panel = overlay.copy()
        cv2.rectangle(panel, (0, 0), (width, 46), (0, 0, 0), -1)
        cv2.addWeighted(panel, 0.55, overlay, 0.45, 0, overlay)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        cv2.putText(overlay, stamp, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        text = "Faces: {0}   Identified: {1}   Tol: {2:.2f}".format(len(faces), known_count, tolerance)
        cv2.putText(overlay, text, (max(12, width - 420), 30), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (180, 220, 255), 1, cv2.LINE_AA)

        with self._lock:
            self._status["faces"] = len(faces)
            self._status["known_faces"] = known_count

        return overlay

    def _active_candidate(self):
        best_code = None
        best_frame = -1
        for code, candidate in self._candidates.items():
            if candidate["frame"] > best_frame:
                best_frame = candidate["frame"]
                best_code = code
        return best_code

    def _track_candidate(self, info, distance, required, frame_number):
        now = time.time()
        code = info["code"]

        candidate = self._candidates.get(code)

        # A resident may be detected twice in one frame (two boxes); only count
        # one hit per frame, otherwise "3 consecutive frames" can be reached in
        # two frames.
        if candidate is not None and candidate["frame"] == frame_number:
            return False

        if candidate is None or (frame_number - candidate["frame"]) > config.MAX_FRAME_GAP:
            candidate = {"count": 0, "seen": now, "frame": frame_number, "first_seen": now}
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
        return self._confirm(info, distance)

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

    def _confirm(self, info, distance):
        """Ask the application to log the check-in; return True when it did."""
        try:
            jpeg = self.get_latest_jpeg()
        except Exception:
            jpeg = None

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
                result = self.on_confirmed(info, distance, jpeg)
                if result is False:
                    recorded = False
            except Exception:
                recorded = False
                # Allow a retry on the next frames instead of waiting for the
                # full cooldown after a database error.
                with self._lock:
                    self._cooldown.pop(info["code"], None)
                print("[camera:{}] confirmation callback failed:".format(self.barangay_id))
                traceback.print_exc()

        if recorded:
            with self._lock:
                self._events.appendleft(event)
                self._last_confirm = event
        return recorded

    def _draw_box(self, frame, left, top, right, bottom, color, label, tag):
        cv2.rectangle(frame, (left, top), (right, bottom), color, 2)
        y = max(0, top - 12)
        cv2.rectangle(frame, (left, y - 24), (left + 10 * len(label) + 12, y + 4), color, -1)
        cv2.putText(frame, label, (left + 6, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        if tag:
            cv2.putText(frame, tag, (left + 6, bottom + 18), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)


class CameraServiceManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._cameras = {}
        # Called as on_confirmed(info, distance, jpeg_bytes) from camera threads.
        self.on_confirmed = None

    def _get_camera_index(self, barangay):
        brgy_id = barangay.get("id") if barangay else None
        try:
            if config.CAMERA_BARANGAY_MAP:
                key = str(brgy_id)
                if key in config.CAMERA_BARANGAY_MAP:
                    return int(config.CAMERA_BARANGAY_MAP[key])
        except Exception:
            pass
        try:
            if barangay and barangay.get("camera_index") is not None:
                return int(barangay["camera_index"])
        except Exception:
            pass
        try:
            settings = db.load_settings()
            if settings.get("camera_index") is not None:
                return int(settings.get("camera_index"))
        except Exception:
            pass
        return int(config.CAMERA_DEFAULT_INDEX)

    def start_camera(self, barangay_id):
        """Open the camera for a barangay (creating the capture thread once)."""
        if not barangay_id:
            return None

        # First-time model loading can take several seconds. Do it before the
        # worker starts so a following stop request is not stuck behind it.
        face_engine.warm_up()

        try:
            barangay = db.get_barangay(barangay_id)
        except Exception:
            barangay = {"id": barangay_id}
        cam_idx = self._get_camera_index(barangay)

        with self._lock:
            cam = self._cameras.get(barangay_id)
            if cam is None:
                cam = BarangayCamera(barangay_id, cam_idx)
                self._cameras[barangay_id] = cam
            elif not cam.is_running():
                # A manual restart picks up a changed camera index.
                cam.camera_index = cam_idx
            if self.on_confirmed is not None:
                cam.on_confirmed = self.on_confirmed

        cam.start()
        return cam

    def stop_camera(self, barangay_id):
        """Close the camera and release the webcam device."""
        cam = self.get_camera(barangay_id)
        if cam is None:
            return None
        cam.stop()
        return cam

    def get_camera(self, barangay_id):
        with self._lock:
            return self._cameras.get(barangay_id)

    def reset_tracking(self, barangay_id):
        cam = self.get_camera(barangay_id)
        if cam is not None:
            cam.reset_tracking()

    def reset_session(self, barangay_id):
        """Clear tracking and the live feed, e.g. when a new event starts."""
        cam = self.get_camera(barangay_id)
        if cam is not None:
            cam.reset_session()

    def get_all_status(self):
        out = []
        with self._lock:
            cams = list(self._cameras.values())
        for cam in cams:
            out.append(cam.get_status())
        return out

    def log_event(self, message, level="INFO", barangay_id=None):
        try:
            db.execute(
                "INSERT INTO system_logs (level, message, barangay_id) VALUES (%s, %s, %s)",
                (level, message[:500], barangay_id)
            )
        except Exception:
            pass


camera_service = CameraServiceManager()
camera_manager = camera_service
