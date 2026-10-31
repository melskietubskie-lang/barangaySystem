"""
Production entry point for the Barangay Evacuation Monitoring System.

Runs the Flask application through Waitress instead of Flask's development
server and writes rotating logs to the logs/ folder.
"""

import logging
import os
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from waitress import serve

import config
from app import app, bootstrap


def configure_logging():
    log_folder = os.path.join(config.BASE_DIR, "logs")
    os.makedirs(log_folder, exist_ok=True)
    log_path = os.path.join(log_folder, "app.log")

    handler = RotatingFileHandler(
        log_path,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    root.addHandler(logging.StreamHandler())

    return log_path


def start_backup_scheduler():
    """Create a backup at startup and then check again every hour.

    backup.py --if-due only creates a new copy when the newest valid backup
    is older than BACKUP_MAX_AGE_HOURS, so this is safe to run repeatedly.
    """
    backup_script = os.path.join(config.BASE_DIR, "backup.py")
    log_path = os.path.join(config.BASE_DIR, "logs", "backup.log")

    def worker():
        while True:
            try:
                with open(log_path, "a", encoding="utf-8") as log_handle:
                    subprocess.run(
                        [sys.executable, backup_script, "--if-due"],
                        cwd=config.BASE_DIR,
                        stdout=log_handle,
                        stderr=subprocess.STDOUT,
                        check=False,
                    )
            except Exception:
                logging.getLogger(__name__).exception(
                    "Automatic backup check failed"
                )
            time.sleep(3600)

    threading.Thread(
        target=worker,
        name="backup-scheduler",
        daemon=True,
    ).start()


def main():
    log_path = configure_logging()
    bootstrap()
    start_backup_scheduler()
    print("[startup] production server: Waitress ({0} threads)".format(
        config.WAITRESS_THREADS
    ))
    print("[startup] automatic backup check enabled (at most once per 24h)")
    print("[startup] log file: {0}".format(log_path))
    serve(
        app,
        host=config.APP_HOST,
        port=config.APP_PORT,
        threads=config.WAITRESS_THREADS,
        ident="BarangayEvacuation",
    )


if __name__ == "__main__":
    main()
