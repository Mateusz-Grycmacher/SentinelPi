# SentinelPi
AI-powered intrusion detection system based on Raspberry Pi 5 and Google Coral Edge TPU. Features real-time person detection, alerts by SMS (GSM router), e-mail, Telegram and ntfy push, and automatic video evidence upload to cloud storage over Wi-Fi.

## Stack
- `debian:bookworm-slim`, Python 3.11
- OpenCV headless (pip) – no GUI in the container, preview is an MJPEG stream
- Edge TPU runtime / `tflite-runtime` / `pycoral` – community builds by [feranick](https://github.com/feranick) (TF 2.17.1), for `amd64` and `arm64`
- `picamera2` (Pi only, `WITH_PICAMERA2=1`)

## Dev (laptop, amd64)
Requires a USB camera at `/dev/video0` and a Coral USB Accelerator.
Models are not in the repository:

```bash
tools/download_models.sh          # default model (--all: every model from the benchmark)
mkdir -p -m 700 recordings state  # clips and arming state: only your user (not created by Docker as root)
docker compose up --build
```

Preview (annotated stream): http://localhost:8080/

## Raspberry Pi 5 (arm64)
```bash
mkdir -p -m 700 recordings state
docker compose -f docker-compose.yml -f docker-compose.pi.yml up -d --build
```
Uses the CSI camera via `picamera2` (full sensor FOV of Camera Module 3 Wide), MJPEG stream on port 8080.
Connect the Coral directly to a USB 3 port (no hub) and use the official 5 A PSU.

## Configuration (env)
| Variable | Default | Description |
|---|---|---|
| `CAMERA_SOURCE` | `opencv` | `opencv` (V4L2) or `picamera2` |
| `CAMERA_DEVICE` | `/dev/video0` | V4L2 device or index |
| `CAMERA_WIDTH` / `CAMERA_HEIGHT` | `1280` / `720` | capture resolution |
| `MODEL_PATH` | SSDLite MobileDet COCO | Edge TPU `.tflite` model |
| `MODEL_TYPE` | `ssd` | `ssd` (detector) or `classifier` (person / not_person) |
| `THRESHOLD` | `0.5` | person score needed to count a frame as "person" |
| `ALARM_FRAMES` | `3` | consecutive person frames to raise `INTRUSION` |
| `CLEAR_FRAMES` | `10` | consecutive frames below `THRESHOLD - CLEAR_MARGIN` to clear |
| `CLEAR_MARGIN` | `0.1` | hysteresis |
| `TTA_ROTATIONS` | empty | extra passes on rotated frames, e.g. `90` (benchmark: hurts, more false positives) |
| `STREAM_PORT` | `8080` | web panel / MJPEG port |
| `PANEL_PIN` | empty | panel PIN, set in `secrets/panel.env`; empty = stream without login, system always armed |
| `PANEL_SESSION_DAYS` | `30` | how long a login lasts on the phone |
| `EXIT_DELAY` / `ENTRY_DELAY` | `30` / `0` | seconds to leave after arming / to disarm after a detection before the alert goes out (0 = alert at once) |
| `STATE_DIR` | `/app/state` | arming state file (mounted from `./state`, survives restarts) |
| `RECORD` | `1` | save intrusion clips |
| `RECORD_FPS` / `RECORD_WIDTH` / `RECORD_CRF` | `5` / `960` / `28` | clip frame rate, width and H.264 quality (higher CRF = smaller file) |
| `PRE_ROLL` / `POST_ROLL` | `5` / `10` | seconds before the first and after the last detection |
| `MAX_CLIP` | `30` | longer intrusions are split into parts of this length (seconds) |
| `KEEP_UPLOADED_MB` | `1000` | local copies of already uploaded files kept up to this size |
| `UPLOAD_URL` / `UPLOAD_SECRET` | empty | Apps Script web app, set in `secrets/upload.env` |
| `NOTIFY_CHANNELS` | `sms,mail,telegram,ntfy` | alert channels; a channel that is not configured is skipped with a warning, `none` = no alerts |
| `ALERT_TEXT` | `SentinelPi: ALARM - wykryto osobę {time}` | alert text, `{time}` = alarm time (SMS transliterates Polish letters to GSM-7) |
| `ALERT_IMAGE` | `1` | attach the snapshot (boxes + time) to e-mail and Telegram |
| `ALERT_COOLDOWN` / `ALERT_MAX_PER_DAY` | `600` / `10` | seconds between alerts / alerts per day, shared by all channels |
| `ALERT_RETRY_FOR` | `1800` | a failed delivery is retried for this many seconds |
| `SMS_NUMBERS` | empty | comma-separated phone numbers for SMS alerts, e.g. `+48600100200,+48600300400` |
| `SMS_ROUTER_URL` / `SMS_USER` / `SMS_PASSWORD` | empty | Teltonika router and its user, set in `secrets/sms.env` |
| `SMS_TLS_FINGERPRINT` | empty | SHA-256 of the router certificate (pinning); `SMS_TLS_VERIFY=0` skips verification |
| `SMS_MODEM` | empty | modem id (e.g. `2-1`), empty = the router's primary modem |
| `MAIL_SUBJECT` | `SentinelPi: ALARM {time}` | e-mail subject (recipients: `MAIL_TO` property of the Apps Script) |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_IDS` | empty | bot token and comma-separated chat ids, set in `secrets/telegram.env` |
| `NTFY_TOPIC` / `NTFY_TOKEN` | empty | ntfy topic (long, random) and optional access token, set in `secrets/ntfy.env` |
| `NTFY_URL` / `NTFY_PRIORITY` | `https://ntfy.sh` / `5` | ntfy server, notification priority 1–5 (5 = urgent) |
| `NTFY_IMAGE` | `0` | `1` = attach the snapshot to ntfy too (by default it goes only by e-mail) |
| `MOTION` | `1` | motion detection, a second alarm next to the person alarm |
| `MOTION_CHANNELS` | `mail,telegram,ntfy` | alert channels for motion (`none` = only record) |
| `MOTION_FRAMES` / `MOTION_CLEAR_FRAMES` | `3` / `10` | consecutive motion / still frames to raise / clear the motion alarm |
| `MOTION_MIN_AREA` / `MOTION_MAX_AREA` | `0.005` / `0.5` | smallest moving region / largest change before it counts as lighting (fractions of the frame) |
| `MOTION_THRESHOLD` / `MOTION_TEXTURE` | `0.5` / `5` | correlation below which a region changed / contrast a region needs to be compared |
| `MOTION_LEARN` / `MOTION_WIDTH` | `0.05` / `320` | background learning rate per frame / analysis width |
| `MOTION_RECORD` | `1` | motion while armed also records a clip |
| `MOTION_ALERT_TEXT` / `MOTION_MAIL_SUBJECT` / `MOTION_NTFY_TITLE` | `SentinelPi: wykryto ruch {time}` / `SentinelPi: ruch {time}` / `SentinelPi: ruch` | motion alert texts |
| `MOTION_NTFY_PRIORITY` | `4` | ntfy priority of motion alerts (the person alarm is 5) |
| `MOTION_ALERT_COOLDOWN` / `MOTION_ALERT_MAX_PER_DAY` | `600` / `20` | motion alerts: seconds between them / per day (separate from the person alarm) |

## Arming and disarming (web panel)
With `PANEL_PIN` set, `http://<pi>:8080/` asks for the PIN and shows the state, **Uzbrój** / **Rozbrój**
buttons and the preview.

| State | Detection | Recording | Alerts |
|---|---|---|---|
| `DISARMED` | runs (preview) | no, nothing is uploaded | no |
| `ARMING` (`EXIT_DELAY`, 30 s) | runs | no - time to leave and lock the door | no |
| `ARMED` | runs | yes, from the first detection (person or motion) | at once (or after `ENTRY_DELAY` unless disarmed) |

Only an armed system records: disarming (or arming again) ends a running clip at once, without
the post-roll, and drops the pre-roll buffer, so no clip and no upload contains the disarmed time
or the exit delay. Clips finished while armed still wait in the outbox and are uploaded later.

- **Leaving:** open the panel on the phone, press **Uzbrój**, leave within 30 s. A person still in
  view when the exit delay ends triggers the alert.
- **Coming back:** disarm on the phone before opening the door (the panel works as soon as the phone
  is in the camper's Wi-Fi). With the default `ENTRY_DELAY=0` the alert goes out at the first
  detection. `ENTRY_DELAY=30` gives 30 s to disarm after entering: the clip is still recorded and
  uploaded, the alert is cancelled, and an intruder who leaves within the 30 s still triggers it.
- The state is saved in `./state/arming.json`, so a restart or a power cut keeps the system armed.
  The very first start (no file) is armed; a damaged file also means armed.
- Without `PANEL_PIN` nothing can disarm the system: it is always armed, without delays.

Setup:
```
cp secrets/panel.env.example secrets/panel.env && chmod 600 secrets/panel.env   # set PANEL_PIN
docker compose up -d
```

Security:
- Every page, the stream and the API need the login. The session cookie is `HttpOnly` and
  `SameSite=Strict`, arm / disarm also need a custom header, so another web page cannot use them.
- After 5 wrong PINs the login is locked for 30 s, doubling with every further wrong PIN (max 5 min).
- The panel is plain HTTP: the PIN is as private as the Wi-Fi it travels over (WPA2/WPA3, strong
  password). To use it from outside the camper, connect through a VPN (e.g. WireGuard or Teltonika
  RMS VPN on the router); never forward port 8080 to the internet.

## Motion detection
A second alarm next to the person alarm, with its own alerts (`MOTION_CHANNELS`, ntfy priority 4,
own cooldown and daily limit). Frames are compared with a slowly learnt background by their
structure, not their brightness (local normalised cross-correlation, `app/motion.py`), so these
are **not** motion:
- a lamp switched on or off, clouds, sunset, camera exposure changes (brightness scaled or shifted),
- a smooth beam or spot of light, a gradual shadow,
- a flash or headlights that saturate part of the image (clipped regions are skipped),
- a light switched on in a dark room (brightness step over x1.4, or over 50 % of the frame changed
  at once: the background is reset).

A single-frame flash never raises the alarm, which needs `MOTION_FRAMES` (3) motion frames in a row;
regions under 0.5 % of the frame (insects, noise) are ignored; something that moved and stays still
is learnt into the background within a few seconds. Known limit: the sharp edge of a moving shadow
(e.g. a window frame lit by passing headlights) changes the pattern and can still look like motion;
raise `MOTION_FRAMES` or `MOTION_MIN_AREA` if it happens. The preview shows motion regions in yellow,
`MOTION` while the motion alarm is on and `light change` for an ignored lighting change.

## Intrusion clips and Google Drive upload
When `INTRUSION` is raised and a person is detected, the app saves to `recordings/`:
- `<YYYYmmdd-HHMMSS>_alarm.jpg` – snapshot at the alarm, uploaded first,
- `<YYYYmmdd-HHMMSS>_pNN.mp4` – H.264 clip at `RECORD_FPS` from `PRE_ROLL` s before the first detection
  to `POST_ROLL` s after the last one, split every `MAX_CLIP` s so parts leave the device during the intrusion.

Clips are fragmented MP4: a clip cut by a power loss stays playable and is queued on the next start.
Files wait in `recordings/outbox/` until uploaded (retries with backoff, survives Wi-Fi drops and restarts),
then move to `recordings/uploaded/`.

The upload goes through a Google Apps Script web app running as the Drive owner, restricted twice:
- the script has only the `drive.file` scope (`tools/appsscript.json`), so it can access only the files
  and folder it created itself, never the rest of the Drive,
- every request is signed with HMAC-SHA256 (timestamp, random nonce, file name, type and SHA-256);
  the secret never leaves the device, a captured request cannot be replayed or altered, and unsigned
  requests are rejected before the Drive is touched. The device clock must be right (NTP, ±5 min),
- the device can only **create** files in that folder: it cannot list, read or delete anything,
  so a stolen device cannot remove the evidence,
- a daily limit (500 files / 1 GB, `MAX_FILES_PER_DAY` / `MAX_BYTES_PER_DAY` in the script) stops a stolen
  secret from flooding the Drive; over the limit, files wait in the outbox and are retried.

The web app URL is public by nature (Apps Script has no IP filter), so keep it in `secrets/upload.env` only.
If the URL or secret leaks: delete the `SECRET` script property and run `setup` again, and/or create a new deployment.

1. https://script.google.com → *New project*. *Project Settings* → enable *Show "appsscript.json" manifest
   file in editor*, replace its content with `tools/appsscript.json` and paste `tools/drive_upload.gs` into `Code.gs`.
2. For e-mail alerts: *Project Settings → Script properties* → add `MAIL_TO` with the recipient addresses
   (comma-separated).
3. Select `setup` and run it once. The consent screen must ask only for *"See, edit, create and delete only
   the specific Google Drive files you use with this app"* and *"Send email as you"* (Google shows "app not
   verified" – it is your own script: *Advanced → Go to …*). `setup` creates the `SentinelPi` folder and a
   secret; copy the secret from *Project Settings → Script properties → SECRET* (it is not printed, execution
   logs are stored).
4. *Deploy → New deployment → Web app*: execute as **Me**, access **Anyone**. Copy the `/exec` URL.
5. `cp secrets/upload.env.example secrets/upload.env` and fill in `UPLOAD_URL` and `UPLOAD_SECRET`.
6. Test: `docker compose run --rm person-detector python3 -m app.uploader test` – a
   `connection-test_*.txt` file appears in the Drive folder.

After changing the script: *Deploy → Manage deployments → Edit → Version: New version* (the URL stays the same).
When `appsscript.json` gets a new scope, run `setup` once more in the editor to grant it before deploying.

## Alerts
When the alarm switches to `INTRUSION`, one alert goes through every channel in `NOTIFY_CHANNELS`
(default `sms,mail,telegram,ntfy`). A channel that is not configured, unknown or fails to set up (e.g. a
malformed URL or token) is skipped with a warning at start-up; detection, recording and the other
channels keep working. Each channel sends from its own background thread: a failed delivery is retried
with backoff for `ALERT_RETRY_FOR` seconds, permanent errors (wrong password, unknown chat, missing
recipients) are logged and not retried, and a slow channel never delays the others. A new alert is sent
at most every `ALERT_COOLDOWN` seconds and at most `ALERT_MAX_PER_DAY` times a day (kept in memory,
reset when the container restarts). E-mail and Telegram get the snapshot of the alarm frame; ntfy only
the text (see below).

Test every configured channel, or only the named ones (a grey test picture is attached):
```bash
docker compose run --rm person-detector python3 -m app.notifier test
docker compose run --rm person-detector python3 -m app.notifier test ntfy mail
```

### ntfy (push notifications)
Free app without an account or phone number: [ntfy](https://ntfy.sh) – Google Play *"ntfy - PUT/POST to
your phone"* (Philipp C. Heckel), F-Droid, App Store. The device publishes to a topic, every phone
subscribed to it gets an urgent notification. Only the short text is sent there; the snapshot and the
link to the recordings come by e-mail.

On the public `ntfy.sh` server a topic is not protected: anyone who knows its name can read the messages
the server still keeps (hours, not the whole history) and post to it. That is why no picture goes there
by default (`NTFY_IMAGE=1` changes it). Use a long random name and keep it only in `secrets/ntfy.env`;
if it leaks, generate a new one and subscribe again. For full protection reserve the topic with an
access token or run your own server (`NTFY_URL`, `NTFY_TOKEN`).

1. `cp secrets/ntfy.env.example secrets/ntfy.env && chmod 600 secrets/ntfy.env`
2. `docker compose run --rm person-detector python3 -m app.notifier ntfy-topic` and put the printed
   `NTFY_TOPIC=...` into `secrets/ntfy.env`.
3. In the app: **+** (*Subscribe to topic*), enter the same topic, server `ntfy.sh` (or your own).
   On Android allow notifications and turn off battery optimisation for ntfy when asked, so alerts
   arrive immediately also when the phone sleeps.
4. `docker compose run --rm person-detector python3 -m app.notifier test ntfy`

With `NTFY_IMAGE=1`, if the server refuses the snapshot (attachments off, too large), the text alone is sent.

### E-mail
Sent by the same Apps Script as the Drive upload (`UPLOAD_URL` / `UPLOAD_SECRET`), from your Google
account with `MailApp`, to the addresses in the script property `MAIL_TO`, with a link to the Drive
folder. The device holds no mail password: the request is signed like an upload, and the recipients are
not part of it, so a stolen secret cannot send mail to anyone else. Limit: 50 e-mails a day
(`MAX_MAILS_PER_DAY` in the script; a free Google account allows 100 recipients a day).
Setup: steps 1–4 above (`MAIL_TO`, `setup`, new deployment version).

| Error | Cause |
|---|---|
| `unauthorized` | the deployment still runs the old script version (*Manage deployments → New version*) or a wrong secret |
| `mail not configured` | the `MAIL_TO` script property is missing or has no valid address |
| `daily limit` / `mail quota` | the script or the Google daily limit is used up |

### Telegram
1. In Telegram open **@BotFather** → `/newbot`, pick a name; it returns the bot token.
2. Every recipient opens the new bot and presses **Start** (a bot cannot write first). For a group, add the
   bot to the group and send any message there.
3. `cp secrets/telegram.env.example secrets/telegram.env && chmod 600 secrets/telegram.env`, set
   `TELEGRAM_BOT_TOKEN`, then list the chat ids:
   `docker compose run --rm person-detector python3 -m app.notifier telegram-chats`
   and put the wanted ones into `TELEGRAM_CHAT_IDS` (comma-separated, groups are negative).
4. `docker compose run --rm person-detector python3 -m app.notifier test telegram`

The token only lets someone post as this bot; it is never logged. Revoke it in @BotFather (`/revoke`) if it leaks.
`HTTP 403 - Forbidden: bot was blocked by the user` / `chat not found`: the recipient has not pressed Start.

### SMS (Teltonika RUTX50)
Every number in `SMS_NUMBERS` gets one SMS per alert, sent by the
router's modem through the RutOS 7.x REST API. Both API layouts are supported: newer firmware
(`/api/messages/actions/send`) and older 7.x (`/api/mobile_utilities/sms_messages/send/actions/send`,
token in `ubus_rpc_session`); the client detects which one the router has. The cooldown and daily limit
above keep a flickering detector from running up the SIM bill.

#### Router
1. **SIM:** it must support outgoing SMS, including international SMS when the numbers are in another
   country (data-only, IoT/M2M and travel SIMs often do not). The router has one modem, so data and SMS
   use the same SIM. Check first in *Services → Mobile Utilities → Messages → Send*, or over SSH
   (`ssh root@192.168.1.1`, admin password):
   ```
   gsmctl -A 'AT+CSCA?'                 # SMS centre number, must not be empty
   gsmctl -S -s "+48600100200 test"     # test SMS
   ```
2. **HTTPS only from the LAN** (*System → Administration → Access Control*): HTTP and HTTPS access on,
   *Redirect to HTTPS* on, remote HTTP/HTTPS access off, HTTPS port 443.
3. **Certificate** (optional, the factory one expires): *System → Administration → Certificates →
   Certificate generation*, File Type `CA`, Key Size `2048`/`4096` (the default 512 is too weak),
   *Sign The Certificate* on, Days Valid `3650`. Select the new `.cert.pem` / `.key.pem` as server
   certificate and key in *Access Control*; if they are not listed, export them from *Certificates
   Manager*, upload them with *Certificate files from device* off and delete the exported key afterwards.
   Browsers keep warning about a self-signed certificate; the app pins its fingerprint instead.
4. **User:** *System → Administration → User Settings → System Users → Add*: a separate user for
   SentinelPi without two-factor login, so its password can be changed or revoked without touching
   `admin`. If sending returns `HTTP 403`, move it to the `admin` group.

#### Device
1. `cp secrets/sms.env.example secrets/sms.env && chmod 600 secrets/sms.env`, fill in the numbers,
   `SMS_ROUTER_URL=https://192.168.1.1`, user and password.
2. Pin the router certificate:
   `docker compose run --rm person-detector python3 -m app.notifier fingerprint` (on the router's LAN),
   copy the printed `SMS_TLS_FINGERPRINT=...` into `secrets/sms.env`. Run it again after the router
   certificate changes.
3. Test: `docker compose run --rm person-detector python3 -m app.notifier test sms` sends a test SMS to
   every number. What the errors mean:

   | Error | Cause |
   |---|---|
   | `fingerprint mismatch` | the router certificate changed, pin it again |
   | `CERTIFICATE_VERIFY_FAILED` | `SMS_TLS_FINGERPRINT` is empty |
   | `/login: HTTP 401` | wrong user or password |
   | `HTTP 403` | the user may not send SMS (group) |
   | `.../send/actions/send: HTTP 422 - Failed to send message` | the router and the app are fine, the modem / SIM could not send (see Router, step 1) |

## Local Python environment (uv)
`pyproject.toml` mirrors the container: Python 3.11, numpy 1.x, OpenCV headless and the
feranick `tflite-runtime` / `pycoral` wheels (Linux x86_64 / aarch64).

```bash
uv sync                    # runtime + dev tools (pytest, ruff)
uv sync --group train      # + TensorFlow 2.17 for training / conversion
uv run pytest              # unit tests
uv run ruff check app tools tests && uv run ruff format app tools tests
```
The tests need neither a Coral nor a camera: the Edge TPU interpreter, the camera and the Apps Script
endpoint are replaced by fakes (`tests/test_uploader.py` runs a local HTTP server that applies the same
signature, timestamp and replay checks as `tools/drive_upload.gs`, also for e-mail, `tests/test_sms.py` a
fake RutOS API with a self-signed certificate, `tests/test_telegram.py` a fake Bot API, `tests/test_ntfy.py`
a fake ntfy server). The ffmpeg test of `ClipWriter` is
skipped when `ffmpeg` is not installed; everything runs inside the container with:
`docker run --rm -v $PWD:/src:ro sentinelpi:dev sh -c "cp -r /src /w && cd /w && pip install -q --break-system-packages pytest && python3 -m pytest -p no:cacheprovider"`
Using the Coral directly on the host also needs the system library `libedgetpu1-std`
(`16.0TF2.17.1`, ubuntu24.04 build from github.com/feranick/libedgetpu); otherwise run on the TPU via Docker.

## Code layout
`app/main.py` (loop) · `camera.py` (threaded capture, latest frame only) · `detector.py`
(Edge TPU models, common `predict() -> person_score`) · `alarm.py` (hysteresis state machine) ·
`arming.py` (armed / disarmed, exit and entry delay) · `motion.py` (lighting-robust motion detection) · `auth.py` (panel PIN, sessions) ·
`overlay.py` · `outputs.py` (web panel, MJPEG) · `recorder.py` (pre/post-roll clips, ffmpeg) ·
`uploader.py` (outbox → Apps Script) · `notifier.py` (alert dispatch, CLI) · `alerts/` (`sms.py` Teltonika,
`mail.py` via Apps Script, `telegram.py` bot, `ntfy.py` push) · `config.py`; `tools/drive_upload.gs` (Drive and e-mail endpoint)

## Model evaluation
`tools/build_eval_set.py` builds a person / not_person test set from COCO val2017
(full people, rotated 90/180°, head / arm / legs crops from keypoints, negatives),
`tools/benchmark.py` measures Edge TPU latency, CPU-side ops, AUC and recall per category
at a threshold giving <= 1% false positives.

```bash
# COCO annotations: annotations_trainval2017.zip -> data/annotations/{person_keypoints,instances}_val2017.json
docker run --rm -u $(id -u):$(id -g) -v $PWD:/w -w /w sentinelpi:dev \
    python3 tools/build_eval_set.py --ann data/annotations --out data/eval
docker run --rm --privileged -v /dev/bus/usb:/dev/bus/usb -v $PWD:/w -w /w sentinelpi:dev \
    python3 -m tools.benchmark --data data/eval models/*_edgetpu.tflite
```

Large models that don't fit the 8 MB on-chip SRAM (e.g. `efficientdet_lite3x_640`) crashed the USB link on the dev laptop.
