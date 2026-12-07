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

## Local Python environment (uv)
`pyproject.toml` mirrors the container: Python 3.11, numpy 1.x, OpenCV headless and the
feranick `tflite-runtime` / `pycoral` wheels (Linux x86_64 / aarch64).

```bash
uv sync                    # runtime + dev tools (ruff)
uv sync --group train      # + TensorFlow 2.17 for training / conversion
uv run ruff check app tools && uv run ruff format app tools
```
Using the Coral directly on the host also needs the system library `libedgetpu1-std`
(`16.0TF2.17.1`, ubuntu24.04 build from github.com/feranick/libedgetpu); otherwise run on the TPU via Docker.

## Code layout
`app/main.py` (loop) · `camera.py` (threaded capture, latest frame only) · `detector.py`
(Edge TPU models, common `predict() -> person_score`) · `alarm.py` (hysteresis state machine) ·
`overlay.py` · `outputs.py` (MJPEG server) · `config.py`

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
