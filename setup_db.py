"""
Setup helper: create the database, apply the schema and create barangays/accounts.
"""

import os
import json
import secrets
import subprocess

from werkzeug.security import generate_password_hash

import config
import db


SCHEMA_FILE = os.path.join(config.BASE_DIR, "schema.sql")
INITIAL_CREDENTIALS_FILE = os.path.join(
    config.BASE_DIR, "FIRST_LOGIN_CREDENTIALS.txt"
)


def _restrict_file(path):
    """Best-effort restriction of a file that contains credentials."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return

    try:
        user = subprocess.run(
            ["whoami"], capture_output=True, text=True, check=True
        ).stdout.strip()
        subprocess.run(
            ["icacls", path, "/inheritance:r"],
            capture_output=True,
            check=False,
        )
        subprocess.run(
            ["icacls", path, "/grant", "{0}:F".format(user)],
            capture_output=True,
            check=False,
        )
    except Exception:
        pass


def save_generated_credentials(entries):
    """Write generated first-login passwords to a restricted local file."""
    is_new = not os.path.isfile(INITIAL_CREDENTIALS_FILE)
    with open(INITIAL_CREDENTIALS_FILE, "a", encoding="utf-8", newline="\n") as handle:
        if is_new:
            handle.write("Barangay Evacuation Monitoring System\n")
            handle.write("Initial credentials\n\n")
        for role, username, password in entries:
            handle.write("{0}: {1} / {2}\n".format(role, username, password))
        if is_new:
            handle.write(
                "\nChange these passwords after signing in, then delete this file.\n"
            )
    _restrict_file(INITIAL_CREDENTIALS_FILE)


def split_statements(sql_text):
    statements = []
    current = []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        current.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(current))
            current = []
    if current:
        statements.append("\n".join(current))
    return statements


def apply_schema():
    if not os.path.isfile(SCHEMA_FILE):
        print("schema.sql not found")
        return False

    with open(SCHEMA_FILE, "r", encoding="utf-8") as handle:
        script = handle.read()

    errors = 0
    conn = db.mysql.connector.connect(**config.DB_CONFIG_SERVER)
    try:
        cursor = conn.cursor()
        for statement in split_statements(script):
            if "DROP TABLE" in statement.upper():
                continue
            try:
                cursor.execute(statement)
            except Exception as exc:
                message = str(exc).lower()
                # On an existing database CREATE INDEX reports a duplicate key
                # name; that is expected and harmless.
                if "duplicate key name" in message or "already exists" in message:
                    continue
                print("  ERROR ->", str(exc)[:160])
                errors += 1
        conn.commit()
        cursor.close()
    finally:
        conn.close()
    return errors == 0


def migrate_schema():
    """Align older databases with schema.sql (idempotent, non-destructive)."""
    database = config.DB_CONFIG["database"]

    column = db.query_one(
        "SELECT IS_NULLABLE AS is_nullable FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'evacuation_records' "
        "AND COLUMN_NAME = 'resident_id'",
        (database,),
    )
    if not column:
        return True

    rule = db.query_one(
        "SELECT DELETE_RULE AS delete_rule FROM information_schema.REFERENTIAL_CONSTRAINTS "
        "WHERE CONSTRAINT_SCHEMA = %s AND TABLE_NAME = 'evacuation_records' "
        "AND CONSTRAINT_NAME = 'fk_record_resident'",
        (database,),
    )

    nullable = str(column.get("is_nullable", "")).upper() == "YES"
    set_null = rule is not None and str(rule.get("delete_rule", "")).upper() == "SET NULL"
    if nullable and set_null:
        return True

    try:
        if rule is not None:
            db.execute("ALTER TABLE evacuation_records DROP FOREIGN KEY fk_record_resident")
        db.execute("ALTER TABLE evacuation_records MODIFY resident_id INT DEFAULT NULL")
        db.execute(
            "ALTER TABLE evacuation_records ADD CONSTRAINT fk_record_resident "
            "FOREIGN KEY (resident_id) REFERENCES residents (id) "
            "ON DELETE SET NULL ON UPDATE CASCADE"
        )
        print("Migrated evacuation_records.resident_id -> ON DELETE SET NULL")
        return True
    except Exception as exc:
        print("  ERROR while migrating evacuation_records:", exc)
        return False


def migrate_events_schema():
    """Add the superadmin-managed disaster label to evacuation events."""
    database = config.DB_CONFIG["database"]

    column = db.query_one(
        "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'evacuation_events' "
        "AND COLUMN_NAME = 'disaster_type'",
        (database,),
    )
    if column:
        return True

    try:
        db.execute(
            "ALTER TABLE evacuation_events ADD COLUMN disaster_type "
            "VARCHAR(120) DEFAULT NULL AFTER event_name"
        )
        print("Added evacuation_events.disaster_type")
        return True
    except Exception as exc:
        print("  ERROR while migrating evacuation_events:", exc)
        return False


def migrate_users_schema():
    """Allow global superadmin accounts and account deactivation."""
    database = config.DB_CONFIG["database"]

    brgy_column = db.query_one(
        "SELECT IS_NULLABLE AS is_nullable FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'users' "
        "AND COLUMN_NAME = 'barangay_id'",
        (database,),
    )
    if not brgy_column:
        return True

    active_column = db.query_one(
        "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'users' "
        "AND COLUMN_NAME = 'is_active'",
        (database,),
    )

    try:
        if str(brgy_column.get("is_nullable", "")).upper() != "YES":
            db.execute("ALTER TABLE users MODIFY barangay_id INT DEFAULT NULL")
            print("Migrated users.barangay_id -> nullable (superadmin support)")

        if active_column is None:
            db.execute(
                "ALTER TABLE users ADD COLUMN is_active TINYINT(1) NOT NULL "
                "DEFAULT 1 AFTER role"
            )
            print("Added users.is_active")
        return True
    except Exception as exc:
        print("  ERROR while migrating users table:", exc)
        return False


def ensure_superadmin():
    """Create the first global superadmin account when it does not exist."""
    existing = db.query_one(
        "SELECT id, username FROM users WHERE role = 'SUPERADMIN' ORDER BY id LIMIT 1"
    )
    if existing:
        print("Superadmin account already present ({0}).".format(existing["username"]))
        return True

    username = (os.environ.get("SUPERADMIN_USERNAME") or "superadmin").strip()
    generated = False
    password = os.environ.get("SUPERADMIN_PASSWORD")
    if not password:
        password = secrets.token_hex(10)
        generated = True
    fullname = (os.environ.get("SUPERADMIN_FULLNAME") or "System Superadmin").strip()

    if not username or not password:
        print("ERROR: SUPERADMIN_USERNAME and SUPERADMIN_PASSWORD cannot be empty.")
        return False

    conflict = db.query_one("SELECT id FROM users WHERE username = %s", (username,))
    if conflict:
        print(
            "ERROR: username '{0}' already belongs to another account. "
            "Set SUPERADMIN_USERNAME to a different name.".format(username)
        )
        return False

    db.execute(
        "INSERT INTO users (barangay_id, username, password, fullname, role, is_active) "
        "VALUES (NULL, %s, %s, %s, 'SUPERADMIN', 1)",
        (username, generate_password_hash(password), fullname),
    )

    if generated:
        save_generated_credentials([("Superadmin", username, password)])
        print(
            "Created superadmin account -> {0} "
            "(password saved in FIRST_LOGIN_CREDENTIALS.txt)".format(username)
        )
    else:
        print(
            "Created superadmin account -> {0} "
            "(password from SUPERADMIN_PASSWORD)".format(username)
        )
    return True


def load_default_barangay_settings():
    name = "Barangay Monitoring System"
    center = "Barangay Evacuation Center"
    try:
        if os.path.isfile(config.SETTINGS_FILE):
            with open(config.SETTINGS_FILE, "r", encoding="utf-8") as handle:
                data = json.load(handle)
                if isinstance(data, dict):
                    name = data.get("barangay_name") or name
                    center = data.get("evacuation_center") or center
    except Exception:
        pass
    return name, center


def ensure_barangays_and_admin():
    name, center = load_default_barangay_settings()

    existing_brgy = db.query_one("SELECT id, name FROM barangays ORDER BY id ASC LIMIT 1")
    if existing_brgy:
        brgy_id = existing_brgy["id"]
        print("Barangay already present: {0} (id={1})".format(existing_brgy["name"], brgy_id))
    else:
        brgy_id, _ = db.execute(
            "INSERT INTO barangays (name, evacuation_center, camera_index) VALUES (%s, %s, %s)",
            (name, center, 0),
        )
        print("Created barangay: {0} (id={1})".format(name, brgy_id))

    existing_admin = db.query_one("SELECT id, username FROM users WHERE username = %s", ("admin",))
    if existing_admin:
        # ensure linked to first barangay
        db.execute("UPDATE users SET barangay_id = %s WHERE id = %s AND (barangay_id IS NULL OR barangay_id = 0)", (brgy_id, existing_admin["id"]))
        print("Admin account already present ({0}).".format(existing_admin["username"]))
        return

    password = os.environ.get("ADMIN_PASSWORD")
    generated = False
    if not password:
        password = secrets.token_hex(10)
        generated = True

    db.execute(
        "INSERT INTO users (barangay_id, username, password, fullname, role) VALUES (%s, %s, %s, %s, 'ADMIN')",
        (brgy_id, "admin", generate_password_hash(password), "Barangay Administrator"),
    )
    if generated:
        save_generated_credentials([("Barangay admin", "admin", password)])
        print(
            "Created admin account -> admin "
            "(password saved in FIRST_LOGIN_CREDENTIALS.txt)"
        )
    else:
        print("Created admin account -> admin (password from ADMIN_PASSWORD)")


def add_barangay_interactive():
    try:
        brgy_name = input("Barangay name: ").strip() or "Barangay"
        center = input("Evacuation center: ").strip() or None
        cam = input("Camera index (0): ").strip() or "0"
        try:
            cam_idx = int(cam)
        except Exception:
            cam_idx = 0
        uname = input("Admin username: ").strip()
        pwd = input("Admin password: ").strip()
        fullname = input("Admin full name: ").strip() or "Barangay Administrator"
        if not uname or not pwd:
            print("Username and password required")
            return
        brgy_id, _ = db.execute(
            "INSERT INTO barangays (name, evacuation_center, camera_index) VALUES (%s, %s, %s)",
            (brgy_name, center, cam_idx),
        )
        db.execute(
            "INSERT INTO users (barangay_id, username, password, fullname, role) VALUES (%s, %s, %s, %s, 'ADMIN')",
            (brgy_id, uname, generate_password_hash(pwd), fullname),
        )
        print("Created barangay '{0}' (id={1}) with admin {2}".format(brgy_name, brgy_id, uname))
    except Exception as e:
        print("Error:", e)


def main():
    import sys

    print("=" * 60)
    print(" SETUP - Barangay Evacuation Monitoring System")
    print("=" * 60)

    db.create_database_if_missing()
    print("Database ready:", config.DB_CONFIG["database"])

    if config.DB_CONFIG["user"] == "root" and not config.DB_CONFIG["password"]:
        print(
            "WARNING: using MySQL root with an empty password. "
            "Create a dedicated account and set it in .env before deployment."
        )

    if not apply_schema():
        print("Schema could not be applied completely - see the errors above.")
        return 1
    print("Schema applied.")

    if not migrate_schema():
        return 1

    if not migrate_events_schema():
        return 1

    if not migrate_users_schema():
        return 1

    ensure_barangays_and_admin()
    if not ensure_superadmin():
        return 1

    if len(sys.argv) > 1 and sys.argv[1] == "add-barangay":
        add_barangay_interactive()

    print("=" * 60)
    print(" Done. Start the application with:  run.bat")
    print(" Or run the production server:      python serve.py")
    print(" Then open http://127.0.0.1:{0}".format(config.APP_PORT))
    print("=" * 60)
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
