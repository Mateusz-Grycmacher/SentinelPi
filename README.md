# SentinelPi
AI-powered intrusion detection system based on Raspberry Pi 5 and Google Coral Edge TPU. Features real-time person detection, SMS alerts via GSM router, and automatic video evidence upload to cloud storage over Wi-Fi.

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
docker compose up --build
```

Preview (annotated stream): http://localhost:8080/

## Raspberry Pi 5 (arm64)
```bash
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
| `STREAM_PORT` | `8080` | MJPEG port |
| `RECORD` | `1` | save intrusion clips |
| `RECORD_FPS` / `RECORD_WIDTH` / `RECORD_CRF` | `5` / `960` / `28` | clip frame rate, width and H.264 quality (higher CRF = smaller file) |
| `PRE_ROLL` / `POST_ROLL` | `5` / `10` | seconds before the first and after the last detection |
| `MAX_CLIP` | `30` | longer intrusions are split into parts of this length (seconds) |
| `KEEP_UPLOADED_MB` | `1000` | local copies of already uploaded files kept up to this size |
| `UPLOAD_URL` / `UPLOAD_SECRET` | empty | Apps Script web app, set in `secrets/upload.env` |
| `SMS_NUMBERS` | empty | comma-separated phone numbers for SMS alerts, e.g. `+48600100200,+48600300400` |
| `SMS_ROUTER_URL` / `SMS_USER` / `SMS_PASSWORD` | empty | Teltonika router and its user, set in `secrets/sms.env` |
| `SMS_TLS_FINGERPRINT` | empty | SHA-256 of the router certificate (pinning); `SMS_TLS_VERIFY=0` skips verification |
| `SMS_MODEM` | empty | modem id (e.g. `2-1`), empty = the router's primary modem |
| `SMS_TEXT` | `SentinelPi: ALARM - wykryto osobe {time}` | message, `{time}` = alarm time; Polish letters are transliterated (GSM-7) |
| `SMS_COOLDOWN` / `SMS_MAX_PER_DAY` | `600` / `10` | seconds between alerts / alerts per day (one alert = one SMS per number) |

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
2. Select `setup` and run it once. The consent screen must ask only for *"See, edit, create and delete only
   the specific Google Drive files you use with this app"* (Google shows "app not verified" – it is your own
   script: *Advanced → Go to …*). `setup` creates the `SentinelPi` folder and a secret; copy the secret from
   *Project Settings → Script properties → SECRET* (it is not printed, execution logs are stored).
3. *Deploy → New deployment → Web app*: execute as **Me**, access **Anyone**. Copy the `/exec` URL.
4. `cp secrets/upload.env.example secrets/upload.env` and fill in `UPLOAD_URL` and `UPLOAD_SECRET`.
5. Test: `docker compose run --rm person-detector python3 -m app.uploader test` – a
   `connection-test_*.txt` file appears in the Drive folder.

After changing the script: *Deploy → Manage deployments → Edit → Version: New version* (the URL stays the same).

## SMS alerts (Teltonika RUTX50)
When the alarm switches to `INTRUSION`, every number in `SMS_NUMBERS` gets one SMS, sent by the
router's modem through the RutOS 7.x REST API. Both API layouts are supported: newer firmware
(`/api/messages/actions/send`) and older 7.x (`/api/mobile_utilities/sms_messages/send/actions/send`,
token in `ubus_rpc_session`); the client detects which one the router has. Sending runs in a background
thread and is retried for up to 30 min when the router or the network is busy. A new alert is sent at
most every `SMS_COOLDOWN` seconds and at most `SMS_MAX_PER_DAY` times a day, so a flickering detector
cannot run up the SIM bill. The limits are kept in memory and reset when the container restarts.

### Router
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

### Device
1. `cp secrets/sms.env.example secrets/sms.env && chmod 600 secrets/sms.env`, fill in the numbers,
   `SMS_ROUTER_URL=https://192.168.1.1`, user and password.
2. Pin the router certificate:
   `docker compose run --rm person-detector python3 -m app.notifier fingerprint` (on the router's LAN),
   copy the printed `SMS_TLS_FINGERPRINT=...` into `secrets/sms.env`. Run it again after the router
   certificate changes.
3. Test: `docker compose run --rm person-detector python3 -m app.notifier test` sends a test SMS to every
   number. What the errors mean:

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
signature, timestamp and replay checks as `tools/drive_upload.gs`, `tests/test_notifier.py` a fake
RutOS API with a self-signed certificate). The ffmpeg test of `ClipWriter` is
skipped when `ffmpeg` is not installed; everything runs inside the container with:
`docker run --rm -v $PWD:/src:ro sentinelpi:dev sh -c "cp -r /src /w && cd /w && pip install -q --break-system-packages pytest && python3 -m pytest -p no:cacheprovider"`
Using the Coral directly on the host also needs the system library `libedgetpu1-std`
(`16.0TF2.17.1`, ubuntu24.04 build from github.com/feranick/libedgetpu); otherwise run on the TPU via Docker.

## Code layout
`app/main.py` (loop) · `camera.py` (threaded capture, latest frame only) · `detector.py`
(Edge TPU models, common `predict() -> person_score`) · `alarm.py` (hysteresis state machine) ·
`overlay.py` · `outputs.py` (MJPEG server) · `recorder.py` (pre/post-roll clips, ffmpeg) ·
`uploader.py` (outbox → Apps Script) · `notifier.py` (SMS via Teltonika) · `config.py`; `tools/drive_upload.gs` (Drive endpoint)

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
