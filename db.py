"""
MySQL / MariaDB access layer.
"""

import json
import os
import threading

import mysql.connector
from mysql.connector import pooling

import config

_pool = None
_pool_lock = threading.Lock()

_settings_cache = {"mtime": None, "data": None}
_settings_lock = threading.Lock()


def _get_pool():
    global _pool
    if _pool is not None:
        return _pool
    with _pool_lock:
        if _pool is None:
            _pool = pooling.MySQLConnectionPool(
                pool_name=config.DB_POOL_NAME,
                pool_size=config.DB_POOL_SIZE,
                pool_reset_session=True,
                **config.DB_CONFIG
            )
    return _pool


def get_connection():
    return _get_pool().get_connection()


class connection:
    def __init__(self, commit=True):
        self.commit = commit
        self.conn = None

    def __enter__(self):
        self.conn = get_connection()
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.conn is not None:
                if exc_type is None and self.commit:
                    self.conn.commit()
                else:
                    self.conn.rollback()
        finally:
            if self.conn is not None:
                self.conn.close()
        return False


def query_all(sql, params=None):
    with connection() as conn:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(sql, params or ())
        rows = cursor.fetchall()
        cursor.close()
        return rows


def query_one(sql, params=None):
    rows = query_all(sql, params)
    return rows[0] if rows else None


def query_value(sql, params=None, default=None):
    with connection() as conn:
        cursor = conn.cursor()
        cursor.execute(sql, params or ())
        row = cursor.fetchone()
        cursor.close()
        return row[0] if row else default


def execute(sql, params=None):
    with connection() as conn:
        cursor = conn.cursor()
        cursor.execute(sql, params or ())
        last_id = cursor.lastrowid
        affected = cursor.rowcount
        cursor.close()
        return last_id, affected


def execute_many(sql, seq_of_params):
    with connection() as conn:
        cursor = conn.cursor()
        cursor.executemany(sql, seq_of_params)
        affected = cursor.rowcount
        cursor.close()
        return affected


def database_exists():
    try:
        found = query_value(
            "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s",
            (config.DB_CONFIG["database"],)
        )
        return bool(found)
    except mysql.connector.Error:
        return False


def create_database_if_missing():
    conn = mysql.connector.connect(**config.DB_CONFIG_SERVER)
    try:
        cursor = conn.cursor()
        cursor.execute(
            "CREATE DATABASE IF NOT EXISTS `{db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci".format(
                db=config.DB_CONFIG["database"]
            )
        )
        cursor.close()
    finally:
        conn.close()


def load_settings():
    settings = dict(config.APP_SETTINGS)
    try:
        if config.SETTINGS_FILE and os.path.isfile(config.SETTINGS_FILE):
            mtime = os.path.getmtime(config.SETTINGS_FILE)
            if _settings_cache["mtime"] == mtime and _settings_cache["data"] is not None:
                settings.update(_settings_cache["data"])
                return settings
            with open(config.SETTINGS_FILE, "r", encoding="utf-8") as handle:
                stored = json.load(handle)
            if isinstance(stored, dict):
                settings.update(stored)
                _settings_cache["mtime"] = mtime
                _settings_cache["data"] = dict(stored)
    except (OSError, ValueError):
        pass
    return settings


def save_settings(values):
    with _settings_lock:
        current = load_settings()
        current.update({k: v for k, v in values.items() if v is not None})
        try:
            current["face_tolerance"] = float(current.get("face_tolerance", 0.5))
            current["consecutive_frames"] = int(current.get("consecutive_frames", 3))
            current["camera_index"] = int(current.get("camera_index", 0))
        except (TypeError, ValueError):
            pass
        current["detection_model"] = str(current.get("detection_model", "yunet-sface"))
        current["camera_mirror"] = bool(current.get("camera_mirror", True))

        # Write to a temporary file first: the camera thread reads settings.json
        # several times per second, so it must never see a half-written file.
        temporary = config.SETTINGS_FILE + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(current, handle, indent=2)
        os.replace(temporary, config.SETTINGS_FILE)

        _settings_cache["mtime"] = os.path.getmtime(config.SETTINGS_FILE)
        _settings_cache["data"] = dict(current)
        return current


def get_barangay(brgy_id):
    if not brgy_id:
        return None
    return query_one("SELECT * FROM barangays WHERE id = %s", (brgy_id,))


def list_barangays():
    return query_all("SELECT * FROM barangays ORDER BY id ASC")
