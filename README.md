# Barangay Evacuation Monitoring System (v2)

A web application that watches a webcam with OpenCV, recognises the residents of
the barangay through their face (OpenCV **YuNet + SFace**) and marks them
**SAFE** automatically in a MySQL/MariaDB database. Everything a barangay
official needs during an evacuation drill - a live camera view, the list of
people who are still missing, the check-in log and a printable report - is in
one place.

It supports two camera modes:

* **Local kiosk mode** - the server PC opens its own camera with OpenCV.
* **Online browser mode** - each signed-in user captures frames with the
  camera on their own laptop or USB webcam, and the server performs recognition.

* **Camera / detection** &nbsp;&nbsp;OpenCV YuNet (ONNX, CPU) + browser `getUserMedia`
* **Face recognition** &nbsp;&nbsp;OpenCV SFace (128-d face vectors, ONNX)
* **Database** &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;MySQL / MariaDB in XAMPP (`barangay_evacuation`)
* **Web interface** &nbsp;&nbsp;Flask 3 + Waitress (server rendered HTML + live camera)
* **Multi-barangay** &nbsp;&nbsp;&nbsp;separate barangay accounts and tenant-isolated residents/data
* **Superadmin** &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;web management of barangays and administrator accounts

> This is the **v2** application. It lives in its own folder and uses its own
> database, so the older project (`project computer vision`) is not touched in
> any way.

---

## 1. Requirements

| Requirement | Version / notes |
|---|---|
| XAMPP | with **MySQL / MariaDB** running (`mysql.exe` in `C:\xampp\mysql\bin`) |
| Python | 3.10 (the included `.venv` is already prepared) |
| Webcam | a server camera for local mode, or each user's own laptop/USB camera for online mode |
| Browser | Chrome, Edge or Firefox (camera capture uses `getUserMedia`) |
| Face models | two ONNX files (~37 MB) in `models/`, downloaded once (`python download_models.py`) |

An internet connection is only needed once to download the face models for a
local installation. Online use additionally needs HTTPS hosting (section 2.8).

---

## 2. First time setup

### 2.1 Start XAMPP

The launchers start **MySQL / MariaDB** automatically if it is not already
running. You can also start it from the **XAMPP Control Panel**. Apache is only
needed if you want to use phpMyAdmin. MariaDB listens on `127.0.0.1:3306` only.

The application reads its database credentials from the local `.env` file.
This installation uses the dedicated MySQL account `barangay_app`, not `root`.
Keep `.env` private and never run the deployed application as MySQL `root` with
an empty password. Section 2.7 shows how to create a dedicated account for a
fresh installation.

### 2.2 Create the database

Double click **`run.bat`**. It prepares the database, checks the face models and
starts the production server. The equivalent manual commands are:

```bat
.venv\Scripts\python.exe setup_db.py
.venv\Scripts\python.exe serve.py
```

`run.bat` stops with a clear message when the virtual environment, MySQL or
the face models are missing; it never starts a half-configured server.

`setup_db.py`

* creates the database `barangay_evacuation` (if it does not exist),
* creates the seven tables (`users`, `barangays`, `residents`,
  `face_encodings`, `evacuation_events`, `evacuation_records`, `system_logs`),
* keeps existing data and upgrades older tables in place (for example the
  resident foreign key of `evacuation_records`, nullable superadmin accounts,
  the `is_active` account flag and the event `disaster_type`),
* creates the first barangay administrator and global superadmin with
  **random generated passwords** unless you supply passwords explicitly.

> The generated first-login passwords are written to
> `FIRST_LOGIN_CREDENTIALS.txt`. Sign in, change both passwords, then delete
> that file. Barangay admins cannot change their own password; the superadmin
> resets passwords from **Barangays & Accounts -> Edit Account**.

To choose the first passwords yourself, set them before running setup:

```bat
set ADMIN_PASSWORD=use-a-strong-password-here
set SUPERADMIN_USERNAME=owner
set SUPERADMIN_PASSWORD=use-another-strong-password-here
.venv\Scripts\python.exe setup_db.py
```

These values are only used when the first accounts are created. They do not
overwrite existing account passwords.

### 2.3 Download the face models (once)

```bat
.venv\Scripts\python.exe download_models.py
```

This puts `face_detection_yunet_2023mar.onnx` and
`face_recognition_sface_2021dec.onnx` into `models/` and verifies that OpenCV
can load them. Both come from the official OpenCV Zoo. The application refuses
to start the camera if they are missing and shows a clear message.

### 2.4 Start the application

```bat
run.bat
```

or, if the database and models are already prepared:

```bat
.venv\Scripts\python.exe serve.py
```

`serve.py` runs the application through **Waitress**, the production WSGI
server, and writes rotating logs to `logs/app.log`. `python app.py` remains
available for development, but it uses Flask's development server and should
not be used for deployment.

Then open <http://127.0.0.1:5001>.

* **Barangay Admin** tab: one barangay's residents, camera, records and reports.
* **Superadmin** tab: all barangays and administrator accounts.

The generated first-login passwords are in `FIRST_LOGIN_CREDENTIALS.txt`.
The selected tab only changes the form; the role stored in the database always
decides what the account can access.

| | |
|---|---|
| Application | <http://127.0.0.1:5001> |
| phpMyAdmin | <http://localhost/phpmyadmin> |
| Database | `barangay_evacuation` |
| Application log | `logs/app.log` |

### 2.5 Backups

Run **`backup.bat`** or:

```bat
.venv\Scripts\python.exe backup.py
```

Each run creates `backups/<timestamp>/` containing:

* `database.sql` - a consistent dump of the `barangay_evacuation` database,
* `uploads/` - resident enrolment photos and any other local uploads,
* `manifest.json` - backup metadata.

The newest **14** backups are kept by default. Set `BACKUP_KEEP` to change that.

The production server also checks the backup age at startup and once per hour.
If the newest backup is older than **24 hours**, it creates a new one
automatically and writes the result to `logs/backup.log`. Change the interval
with `BACKUP_MAX_AGE_HOURS`. You can run the same check manually with
**`backup_if_due.bat`**.

Copy the newest backup to another drive or off-site storage. Test a restore
before relying on it.

### 2.6 Start automatically at sign-in

**`install_autostart.bat`** puts a shortcut to **`start_hidden.vbs`** in the
current user's Windows Startup folder. The VBS wrapper runs
**`start_background.bat`** with no visible console window, and startup output
goes to `logs/startup.log`. On sign-in it also starts MySQL if needed and
prepares the database. Remove the shortcut with **`remove_autostart.bat`**. No
administrator rights are required.

If XAMPP is installed somewhere other than `C:\xampp`, set `MYSQL_HOME` before
starting the app (for example `set MYSQL_HOME=D:\xampp\mysql`).

The local kiosk mode must run inside the signed-in Windows user session because
it needs access to the server camera. Online browser mode only needs the server
process; each user's camera stays on that user's own device.

### 2.7 Deployment security

* **MySQL is bound to `127.0.0.1`.** It is not reachable from other computers.
  Keep it that way unless you fully understand the firewall implications.

* XAMPP's `root`/phpMyAdmin account is separate from the app. If several people
  use this Windows account, set a strong `root` password in phpMyAdmin and
  update `C:\xampp\phpMyAdmin\config.inc.php` to match.

* **Do not use MySQL `root` for the application.** Create a dedicated account
  and grant it access only to this database. For a fresh installation, run this
  once in phpMyAdmin or `mysql.exe`, using your own strong password:

  ```sql
  CREATE USER 'barangay_app'@'localhost' IDENTIFIED BY 'replace-with-a-strong-password';
  CREATE USER 'barangay_app'@'127.0.0.1' IDENTIFIED BY 'replace-with-a-strong-password';
  GRANT ALL PRIVILEGES ON `barangay_evacuation`.* TO 'barangay_app'@'localhost';
  GRANT ALL PRIVILEGES ON `barangay_evacuation`.* TO 'barangay_app'@'127.0.0.1';
  FLUSH PRIVILEGES;
  ```

  Then put the same credentials in `.env`:

  ```ini
  DB_HOST=127.0.0.1
  DB_PORT=3306
  DB_USER=barangay_app
  DB_PASS=replace-with-a-strong-password
  DB_NAME=barangay_evacuation
  ```

* Keep `.env` private. It is already excluded by `.gitignore` if the project is
  ever placed under Git. Restrict it to the Windows account that runs the app.

* The server binds to `127.0.0.1`. Public traffic arrives only through the
  Tailscale Funnel described in 2.8, which forwards to `127.0.0.1:5001`; nothing
  else on the machine is exposed. MySQL and phpMyAdmin stay unreachable from the
  internet.

* `SESSION_COOKIE_SECURE=1` is set because the site is now served over HTTPS.
  Use the `https://desktop-43jrdki.tailf96257.ts.net/` address everywhere. Plain
  `http://127.0.0.1:5001` still loads pages but cannot keep a signed-in session.

* Failed logins are throttled to **5 attempts per 5 minutes per username/IP**
  and then locked for **5 minutes**. These values can be changed with
  `LOGIN_MAX_ATTEMPTS`, `LOGIN_WINDOW_SECONDS` and `LOGIN_LOCKOUT_SECONDS`.

* Responses send `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: SAMEORIGIN` and a camera-only `Permissions-Policy`.

* Dependencies in `requirements.txt` are pinned. Reinstall with:

  ```bat
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  ```

### 2.8 Online use over the internet

The online mode lets an authorized user open the site from their own laptop and
use **their own camera**. The browser captures frames and posts them to the
application, where the existing face engine performs recognition. The user's
camera is never opened by the server.

**Do not port-forward the local `127.0.0.1:5001` server as-is.** This installation
uses **Tailscale Funnel**, which publishes the local server over HTTPS without
opening a router port:

```
https://desktop-43jrdki.tailf96257.ts.net/
|-- proxy http://127.0.0.1:5001
```

### How it was set up (one time)

1. Install Tailscale for Windows and sign in with the barangay's account.
2. In the Tailscale admin console, enable **Funnel** for the machine and enable
   **HTTPS certificates** for the tailnet (Funnel requires both).
3. Publish the app: `tailscale funnel --bg 5001`
4. Confirm: `tailscale funnel status`
5. `.env` must contain:

   ```
   TRUST_PROXY=1
   SESSION_COOKIE_SECURE=1
   BROWSER_CAMERA_CAPTURE_MS=1200
   ```

6. Restart the app (`start_hidden.vbs`) so the new settings load.

`TRUST_PROXY=1` lets Flask honour the tunnel's `X-Forwarded-Proto` and
`X-Forwarded-For` headers, so redirects stay on HTTPS and the login throttle
sees the real client IP. It is safe here because Waitress still binds only
`127.0.0.1`. **Do not enable it when nothing is proxying the app.**

To stop publishing: `tailscale funnel --https=443 off`. The tunnel and its
settings survive reboots; the Tailscale service is set to Automatic.

### What changes once HTTPS is the only public entry point

- With `SESSION_COOKIE_SECURE=1`, the login cookie is never sent over plain HTTP.
  Open the `https://desktop-43jrdki.tailf96257.ts.net/` address on **every**
  machine, including this one. `http://127.0.0.1:5001` still serves the pages but
  cannot keep a signed-in session.
- Browsers only allow camera access on HTTPS (or `localhost`), which is why the
  tunnel is required for remote users.
- MySQL, phpMyAdmin and the LAN address stay private. Only the Funnel URL is
  reachable from the internet.
- The Funnel URL is public: anyone who has it reaches the login page. Password
  strength and the 5-attempts/5-minute lockout are the only gate, so give every
  operator their own account and a unique password.

### Accounts and concurrency

Each browser camera session belongs to one `(barangay, user)` pair. **One login
per person who operates a camera.** Two people sharing an account collide: the
frame counters merge, Stop closes both, and the 3-frame confirmation can be
split between two cameras.

Measured on this machine (i7-9750H, 640x480 frames, YuNet + SFace): **about
71 ms of CPU per frame**. Six operators at 1200 ms each is roughly 5 frames per
second, about **36% of one core**, so 4-6 concurrent cameras are comfortable.
Raise `BROWSER_CAMERA_CAPTURE_MS` to 1500-2000 if the machine is also doing
registration work. Keep `WAITRESS_THREADS=8` unless measurements say otherwise.

A home/office PC is still a fragile public server: it must stay powered and
online. Keep sleep/hibernate disabled while on AC, use a UPS if possible, and
move to a hosted server or VPS if the system becomes official records
infrastructure or must survive outages. Keep an off-site backup because the
machine is now the single point of failure.

Browser camera selection uses device names (for example *Integrated Camera* or
*USB Video Device*), not OpenCV's numeric index. The numeric **Camera index**
setting applies only to the server-side kiosk mode. On the monitoring page,
choose **My laptop / USB camera** and pick the camera from the browser list.

Face frames are sensitive personal data, so use HTTPS, keep logs and backups
private, and obtain the residents' consent where required.


---

## 3. How the system is used

### 3.1 Register a resident

1. **Register Resident** in the sidebar -> fill in the personal data ->
   *Save & Capture Photos*.
2. The capture page opens the webcam. Take **3 to 10 photos** (5 or more is
   best) of the resident's face - face the camera, good light, slightly
   different angles. A photo that contains no face is rejected and can be
   retaken. Instead of the webcam you can **Upload Photos**: select several
   files at once and they are processed one by one, up to the limit of 10.
3. Every photo is turned into a 128-d SFace vector and stored in
   `face_encodings`. The resident is then part of the recognition registry.
   *Finish Enrolment* only becomes available once at least 3 usable photos
   are stored.
4. To correct a resident's name, age, contact details, address, family or
   notes, press **Edit** in the Residents list. The resident ID and face
   photos stay unchanged, and old check-in records keep the name that was
   recorded at that time.

### 3.2 Live monitoring

The camera starts **closed**. On the monitoring page choose a camera mode:

* **My laptop / USB camera** - for online users. Allow the browser to use the
  camera, pick the device from the list, then click **Open Camera**. The
  browser sends JPEG frames to the server; the server recognises faces and
  returns the boxes and check-in results.
* **Server camera (this PC)** - the original local kiosk mode. It opens the
  camera attached to the server PC and shows the MJPEG stream.

**Close Camera** stops the selected mode and releases the camera. Green box =
known resident, red box = unknown face. As soon as a registered resident is
recognised in several frames in a row (within a short window, see *Consecutive
frames* in the Settings page) the system

* writes a row into `evacuation_records` (`method = FACE`),
* sets `residents.status = 'SAFE'` and `last_seen_at`,
* updates the counters on the dashboard and the event totals,
* shows a toast + beep in the browser.

The same resident is not logged again for 60 seconds (cooldown).

### 3.3 Manual check-in

If somebody cannot be recognised (mask, glasses, different lighting), use the
**Manual Check-in** panel on the monitoring page: search for the name and press
*Mark Safe* - the record is stored with `method = MANUAL`.

### 3.4 Reports

* **Evacuation Records** - every check-in, filterable by event, method or name,
  with a CSV export (`Export CSV`). Superadmins can delete one record, or delete
  an event together with every record that belongs to it. These deletions are
  permanent, so make a backup before cleaning up history.
* **Reports** - progress per family / household, the list of people who are
  not safe yet, check-in methods and a daily overview; printable
  (`Print Report`).
* **Dashboard** - live counters, the current disaster event, the active event,
  per household progress and the feed of the latest check-ins.

### 3.5 Starting a new drill

The **New Event** button on the dashboard closes the running event, opens a new
one and resets every resident back to `NOT EVACUATED`, so the next drill starts
with a clean sheet while the old records are kept. It also clears the live
**Recent Detections** feed on the monitoring page, so old check-ins do not carry
over into the new event.

The **Disaster Event** card is controlled by the superadmin. After opening a
barangay workspace, the superadmin can type the ongoing disaster (for example
Typhoon, Flood or Fire) and save it. Barangay admins see the disaster event
read-only on their dashboard.

### 3.6 Superadmin: barangays and accounts

Sign in through the **Superadmin** tab. The **Barangays & Accounts** page is
the control panel for the whole installation:

* create a barangay and set its evacuation center and camera index,
* open **Manage** on a barangay to change its details,
* create that barangay's **single** admin account (the form is replaced by a
  notice once the account exists),
* **edit** an account's username, full name, password and assigned barangay,
* enable or disable accounts (a disabled account can no longer sign in),
* delete a barangay and everything in it (see *Deleting a barangay* below).

A superadmin can also work inside any barangay. Press **Open Workspace** on a
barangay row (or on its Manage page). The same dashboard, residents, face
enrollment, camera, records, reports and settings pages then open for that
barangay. The banner at the top shows the barangay currently in use and has
**Switch** and **Exit Workspace** controls.

This gives the superadmin the same day-to-day tools as the barangay admin,
without changing the separate data of the other barangays.

Moving a barangay admin to another barangay changes which residents, records,
events and camera that account can access. The residents and history themselves
stay in their original barangay; the account is not a way to move tenant data.
The change also applies immediately to an admin who is already signed in.

Each barangay admin only sees the residents, events, records and camera of the
barangay linked to their account. Creating a second barangay and a separate
admin account therefore gives you two completely separate tenant views in the
same installation.

### One admin per barangay, one superadmin

The installation enforces two fixed rules:

* **Exactly one admin account per barangay.** Once a barangay has its admin, the
  *Add Admin* form is replaced by a notice and the create route rejects any
  request that tries to add another. Reassigning an admin into a barangay that
  already has one is rejected as well. To change who runs a barangay, edit that
  account (username, full name, password) instead of creating a second one. If
  the admin is locked out, re-enable the account or reset its password - do not
  create a replacement, because a second row cannot exist.
* **Exactly one superadmin.** The *Create Superadmin* form only appears when no
  superadmin exists, and the create route rejects a second one. The last active
  superadmin cannot be disabled.

Because of the one-admin rule, only one camera operator per barangay can stream
at a time: browser camera sessions belong to the account. Two people inside the
same barangay cannot run cameras simultaneously; one operator per barangay is
the supported arrangement.

### Deleting a barangay

The superadmin's barangay page ends with a **Danger Zone** card. It shows what
the deletion would remove - the admin account, residents, face encodings,
events, records and photo files - and requires two confirmations:

1. type `DELETE` exactly, and
2. re-enter the superadmin password.

Both checks run on the server, not just in the page. The deletion runs in one
transaction: face encodings, records, events, residents, the barangay's admin
account, then the barangay row itself. If any step fails, nothing is changed.

After the commit the barangay's photo and snapshot folders are removed from
disk, its local and browser camera sessions are stopped, the face registry is
reloaded so deleted faces stop matching immediately, and an entry is written to
`system_logs` and `logs/app.log` so the deletion stays visible afterwards.

This cannot be undone. A backup taken beforehand is the only way back, and
restoring that backup brings back every barangay, not only the deleted one.
Deleting a barangay also deletes its admin account, so anyone signed in to that
barangay is signed out on their next request.

### Recovering the superadmin password

With a single superadmin, a lost password cannot be repaired from the user
interface. On the server machine, stop the app and run:

```bat
.venv\Scripts\python.exe -c "import db; from werkzeug.security import generate_password_hash; db.execute(\"UPDATE users SET password = %s WHERE role = 'SUPERADMIN'\", (generate_password_hash('choose-a-strong-password'),))"
```

Start the app again and sign in with the new password. This command is
equivalent to full system access, so keep the database credentials and `.env`
private.

---

## 4. Settings (Settings page)

| Setting | Default | Meaning |
|---|---|---|
| Barangay name / evacuation center | *Barangay Monitoring System* / *Barangay Evacuation Center* | shown in the header and on the reports |
| Camera index | `0` | server kiosk mode only: `0` = the normal webcam, `1` = the second one. Online browser users select their camera by name instead |
| Mirror camera image | on | selfie view - the picture is flipped horizontally |
| Face distance | `0.45` | cosine distance between SFace vectors. Lower = stricter, higher = more tolerant. Typical range 0.35 - 0.55 |
| Consecutive frames | `3` | how many frames in a row must match before a resident is marked safe (at least 0.5 s) |

The values are stored in `settings.json` and are read live by the camera
service.

Passwords are not changed from the Settings page. Only a superadmin can reset
an account password, using **Barangays & Accounts -> Edit Account**.

---

## 5. How the recognition works

```
camera frame (local OpenCV stream, or a browser JPEG frame about every 0.7 s)
      |
      |-- OpenCV YuNet detector          ~50-100 ms on a CPU, every frame
      |
      |-- SFace descriptor               128-d vector, normalised; reused while
      |                                 the person stands still
      |
      |-- compare with every enrolled vector of every resident
      |     (numpy dot product, in memory - no database round trip)
      |
      `-- match found in N frames in a row (and at least 0.5 s)
            -> INSERT evacuation_records + status SAFE
```

| Table | Content |
|---|---|
| `residents` | the registered people, their status and last sighting |
| `barangays` | the barangay / evacuation center and its camera index |
| `face_encodings` | one row per photo: the 128-d vector (512 bytes) |
| `evacuation_events` | one row per drill / event |
| `evacuation_records` | the check-in log (face or manual); history is kept when a resident is deleted |
| `system_logs` | audit trail |
| `users` | login accounts: `ADMIN` belongs to one barangay, `SUPERADMIN` manages the installation |

---

## 6. Troubleshooting

**"No camera found" in server mode** - the camera index is wrong, or another
program (Zoom, Teams, the old v1 project) is holding the device. Open
`http://127.0.0.1:5001/settings` and try `0` or `1`, then close and reopen the
camera. Close the other program and restart the application if the message
stays. In online mode, choose **My laptop / USB camera** and select the device
in the browser list instead.

**The browser camera will not open** - camera access requires HTTPS on a public
site, or `localhost` during testing. Allow camera permission for the site,
close other programs that are using the webcam, and reload the page. If the
camera list is empty, click **Open Camera** once to grant permission.

**"No face could be detected in that photo"** - the face was too small, too
dark or covered. Take the photo closer to the camera with light in front of
the person.

**A resident is not recognised** - add more photos (5 or more, different
angles) or raise the face tolerance in the Settings page.

**Port 5001 is already in use** - close the other instance or start the app
with another port:

```bat
set PORT=5002 && .venv\Scripts\python.exe serve.py
```

**"Face model file(s) missing"** - run `python download_models.py` once. The
two ONNX files live in `models/` and are not bundled with the project:

```bat
.venv\Scripts\python.exe download_models.py
```

---

## 7. Project layout

```
project computer vision 2/
|-- app.py               Flask application (all routes)
|-- serve.py             production entry point (Waitress + rotating logs)
|-- camera_service.py    background thread: server camera -> detection -> match -> log
|-- browser_camera_service.py
|                        online session: browser JPEG frames -> detection -> log
|-- face_engine.py       YuNet detection, SFace encoding, resident registry
|-- db.py                MySQL connection pool + helpers
|-- config.py            all settings (DB, camera, thresholds, .env loader)
|-- backup.py            database + uploads backup script
|-- download_models.py   fetches + verifies the two ONNX face models
|-- models/              YuNet + SFace ONNX models (downloaded once)
|-- schema.sql           complete database schema
|-- setup_db.py          creates the database + tables + admin/superadmin accounts
|-- requirements.txt     pinned Python dependencies
|-- run.bat              setup + production server (Waitress)
|-- start_mysql.bat      starts XAMPP MySQL if it is not already running
|-- start_background.bat starts MySQL + the server
|-- start_hidden.vbs     runs start_background.bat with no console window
|-- install_autostart.bat / remove_autostart.bat
|                        Startup-folder shortcut for automatic startup
|-- backup.bat           runs backup.py
|-- backup_if_due.bat    creates a backup only when the newest is over 24h old
|-- .env                 local database credentials (keep private)
|-- FIRST_LOGIN_CREDENTIALS.txt
|                        generated first-login passwords (delete after use)
|-- backups/             database + uploads backups (keep private)
|-- logs/                rotating application logs
|-- templates/           Jinja templates (login, dashboard, register, ...)
|-- static/
|   |-- css/style.css
|   `-- js/capture.js, monitoring.js
|-- uploads/
|   |-- residents/       the enrolment photos
|   `-- snapshots/       kept empty; check-in photo capture is disabled
|-- settings.json        settings changed in the web interface
```

---

## 8. Notes

* The face vectors are biometric data of real people - keep the database and
  the `uploads` folder private, and delete the photos of residents who moved
  away (Residents -> *Delete*). In online mode, camera frames travel to the
  server for recognition, so use HTTPS, restrict access to authorized accounts,
  and document the residents' consent and data-retention rules.
* The recognition runs on the CPU with OpenCV's small ONNX models. Detection
  takes tens of milliseconds and a descriptor is computed in a few
  milliseconds, so the local view runs at 15-30 fps depending on the camera.
  Browser mode uploads about one frame every 0.7 s by default; change
  `BROWSER_CAMERA_CAPTURE_MS` if the server has spare CPU. On a very slow PC,
  lower `DETECT_MAX_WIDTH` (e.g. `480`) in `config.py` to make detection
  roughly twice as fast.
* The MJPEG stream sends each processed frame exactly once. The old build
  re-sent the same frame in a tight loop, which flooded the browser and
  starved the camera thread.
* The old project in `project computer vision` keeps running on port 5000 and
  uses its own database (`evacuation_db`) - both systems can be used side by
  side.
