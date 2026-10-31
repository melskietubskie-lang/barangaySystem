"""
Face engine: detection, enrolment and matching.
"""

import os
import threading

import cv2
import numpy as np

import config
import db


_DETECTOR_LOCK = threading.RLock()
_RECOGNIZER_LOCK = threading.RLock()

_detector = None
_recognizer = None


def missing_models():
    return [
        path for path in (config.YUNET_MODEL, config.SFACE_MODEL)
        if not os.path.isfile(path)
    ]


def _require_models():
    missing = missing_models()
    if missing:
        raise RuntimeError(
            "Face model file(s) missing: {0}. Run: python download_models.py".format(
                ", ".join(os.path.basename(p) for p in missing))
        )


def _get_detector(width=640, height=480):
    global _detector
    with _DETECTOR_LOCK:
        if _detector is None:
            _require_models()
            _detector = cv2.FaceDetectorYN.create(
                config.YUNET_MODEL,
                "",
                (int(width), int(height)),
                config.DETECT_SCORE_THRESHOLD,
                config.DETECT_NMS_THRESHOLD,
                5000,
            )
        return _detector


def _get_recognizer():
    global _recognizer
    with _RECOGNIZER_LOCK:
        if _recognizer is None:
            _require_models()
            _recognizer = cv2.FaceRecognizerSF.create(config.SFACE_MODEL, "")
        return _recognizer


def warm_up():
    _get_detector()
    _get_recognizer()
    return True


def load_image(path):
    return cv2.imread(path)


def load_rgb(path):
    image = cv2.imread(path)
    if image is None:
        return None
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def _detect_rows(rgb_frame, max_width=None):
    if rgb_frame is None or rgb_frame.size == 0:
        return [], 1.0, None

    if max_width is None:
        max_width = config.DETECT_MAX_WIDTH

    height, width = rgb_frame.shape[:2]
    scale = 1.0
    prepared = rgb_frame

    if max_width and width > max_width:
        scale = max_width / float(width)
        prepared = cv2.resize(
            rgb_frame,
            (int(round(width * scale)), int(round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )

    detector = _get_detector(prepared.shape[1], prepared.shape[0])

    with _DETECTOR_LOCK:
        detector.setInputSize((prepared.shape[1], prepared.shape[0]))
        _ok, faces = detector.detect(prepared)

    if faces is None:
        return [], scale, prepared

    return [row for row in faces], scale, prepared


def _row_location(row, scale):
    x, y, width, height = (float(value) for value in row[:4])
    x, y = x / scale, y / scale
    width, height = width / scale, height / scale
    return (
        int(round(y)),
        int(round(x + width)),
        int(round(y + height)),
        int(round(x)),
    )


def _encode_row(prepared_frame, row):
    if prepared_frame is None:
        return None

    recognizer = _get_recognizer()

    try:
        with _RECOGNIZER_LOCK:
            aligned = recognizer.alignCrop(prepared_frame, row)
            feature = recognizer.feature(aligned)
    except cv2.error as exc:
        print("[face_engine] encoding error:", exc)
        return None

    if feature is None:
        return None

    vector = np.asarray(feature, dtype=config.ENCODING_DTYPE).reshape(-1)
    norm = float(np.linalg.norm(vector))
    if norm <= 1e-9:
        return None
    return vector / norm


def _same_face_box(first, second, tolerance=0.18):
    t1, r1, b1, l1 = first
    t2, r2, b2, l2 = second
    width1, height1 = max(1, r1 - l1), max(1, b1 - t1)
    width2, height2 = max(1, r2 - l2), max(1, b2 - t2)

    if abs(width1 - width2) > tolerance * max(width1, width2):
        return False
    if abs(height1 - height2) > tolerance * max(height1, height2):
        return False

    centre1 = ((l1 + r1) / 2.0, (t1 + b1) / 2.0)
    centre2 = ((l2 + r2) / 2.0, (t2 + b2) / 2.0)
    drift = max(abs(centre1[0] - centre2[0]) / max(width1, width2),
                abs(centre1[1] - centre2[1]) / max(height1, height2))

    return drift <= tolerance


def detect_faces(frame, model=None, max_size=1024, fast=False, allow_hog=True):
    rows, scale, _prepared = _detect_rows(frame, max_width=max_size)
    return [_row_location(row, scale) for row in rows]


def encode_faces(frame, model=None, cache=None, max_age=10, allow_hog=True):
    rows, scale, prepared = _detect_rows(frame, max_width=config.DETECT_MAX_WIDTH)

    if not rows:
        if cache is not None:
            cache.clear()
        return []

    previous = list(cache) if cache is not None else []
    results = []
    updated = []
    reused = set()

    for row in rows:
        location = _row_location(row, scale)
        encoding = None
        age = 0

        for index, entry in enumerate(previous):
            if index in reused or entry["age"] >= max_age:
                continue
            if _same_face_box(location, entry["location"]):
                encoding = entry["encoding"]
                age = entry["age"] + 1
                reused.add(index)
                break

        if encoding is None:
            encoding = _encode_row(prepared, row)
            if encoding is None:
                continue

        results.append((location, encoding))
        updated.append({"location": location, "encoding": encoding, "age": age})

    if cache is not None:
        cache[:] = updated

    return results


def encode_image_array(image):
    """Return the encoding of the largest face in a BGR image, or None."""
    rows, scale, prepared = _detect_rows(image, max_width=1024)
    if not rows:
        return None

    rows.sort(key=lambda row: float(row[2]) * float(row[3]), reverse=True)
    return _encode_row(prepared, rows[0])


def decode_image_bytes(data):
    """Decode an uploaded file; returns a BGR image or None when invalid."""
    if not data:
        return None
    buffer = np.frombuffer(data, dtype=np.uint8)
    if buffer.size == 0:
        return None
    return cv2.imdecode(buffer, cv2.IMREAD_COLOR)


def encode_image_file(path, model=None):
    image = load_image(path)
    if image is None:
        return None
    return encode_image_array(image)


def store_encoding(resident_db_id, encoding):
    """Persist one already-computed encoding for a resident."""
    db.execute(
        "INSERT INTO face_encodings (resident_id, encoding, model) VALUES (%s, %s, %s)",
        (resident_db_id, encoding.tobytes(), config.ENCODING_MODEL_NAME),
    )


def store_encodings(resident_db_id, image_paths, model=None):
    stored = 0
    failed = 0
    blobs = []

    for path in image_paths:
        encoding = encode_image_file(path, model=model)
        if encoding is None:
            failed += 1
            continue
        blobs.append((resident_db_id, encoding.tobytes(), config.ENCODING_MODEL_NAME))

    if blobs:
        db.execute_many(
            "INSERT INTO face_encodings (resident_id, encoding, model) VALUES (%s, %s, %s)",
            blobs
        )
        stored = len(blobs)

    return stored, failed


class FaceRegistry:
    def __init__(self):
        self._lock = threading.RLock()
        self._residents = {}
        self._version = 0

    def reload(self):
        rows = db.query_all(
            "SELECT r.id AS db_id, r.barangay_id AS barangay_id, r.resident_id AS code, "
            "       r.fullname AS fullname, r.family_name AS family_name, r.status AS status, "
            "       e.encoding AS encoding "
            "FROM residents r "
            "JOIN face_encodings e ON e.resident_id = r.id "
            "WHERE e.model = %s "
            "ORDER BY r.barangay_id, r.id, e.id",
            (config.ENCODING_MODEL_NAME,),
        )

        residents = {}
        for row in rows:
            code = row["code"]
            brgy = row.get("barangay_id")
            key = (brgy, code)
            info = residents.setdefault(
                key,
                {
                    "db_id": row["db_id"],
                    "barangay_id": brgy,
                    "code": code,
                    "fullname": row["fullname"],
                    "family_name": row["family_name"],
                    "status": row["status"],
                    "encodings": [],
                },
            )
            raw = row["encoding"]
            if isinstance(raw, memoryview):
                raw = raw.tobytes()
            if isinstance(raw, (bytes, bytearray)) and len(raw) == config.ENCODING_DIMENSION * 4:
                vector = np.frombuffer(bytes(raw), dtype=config.ENCODING_DTYPE).copy()
                norm = float(np.linalg.norm(vector))
                if norm > 1e-9:
                    info["encodings"].append(vector / norm)

        with self._lock:
            self._residents = residents
            self._version += 1

        return len(residents)

    @property
    def version(self):
        with self._lock:
            return self._version

    @property
    def resident_count(self):
        with self._lock:
            return len(self._residents)

    def resident_count_for(self, barangay_id):
        with self._lock:
            count = 0
            for (brgy, _code), info in self._residents.items():
                if brgy == barangay_id and info.get("encodings"):
                    count += 1
            return count

    def snapshot(self):
        with self._lock:
            return dict(self._residents)

    def match(self, encoding, tolerance=None, preferred=None, preferred_brgy=None, barangay_id=None, margin=0.0):
        if tolerance is None:
            try:
                tolerance = float(
                    db.load_settings().get("face_tolerance", config.FACE_MATCH_TOLERANCE)
                )
            except Exception:
                tolerance = float(config.FACE_MATCH_TOLERANCE)

        best = None
        preferred_best = None

        with self._lock:
            residents = list(self._residents.values())

        for info in residents:
            if barangay_id is not None and info.get("barangay_id") != barangay_id:
                continue
            if not info.get("encodings"):
                continue
            for known in info["encodings"]:
                distance = 1.0 - float(np.dot(encoding, known))
                if best is None or distance < best[1]:
                    best = (info, distance)
                if preferred and info["code"] == preferred and (preferred_brgy is None or info.get("barangay_id") == preferred_brgy):
                    if preferred_best is None or distance < preferred_best[1]:
                        preferred_best = (info, distance)

        if best is None or best[1] > tolerance:
            return None

        if preferred_best is not None:
            if preferred_best[1] <= tolerance and preferred_best[1] <= best[1] + margin:
                return preferred_best

        return best


registry = FaceRegistry()
