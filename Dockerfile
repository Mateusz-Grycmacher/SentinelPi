# SentinelPi - person detection on Google Coral Edge TPU.
# One Dockerfile for the dev laptop (amd64) and Raspberry Pi 5 (arm64);
# TARGETARCH is set automatically by BuildKit.
FROM debian:bookworm-slim

ARG TARGETARCH
# Versions must stay in sync: pycoral 2.0.3 is built against TF 2.17.1.
ARG TF_VERSION=2.17.1
ARG LIBEDGETPU_TAG=16.0TF2.17.1-1
ARG LIBEDGETPU_VERSION=16.0tf2.17.1-1
ARG PYCORAL_TAG=2.0.3TF2.17.1
ARG PYCORAL_VERSION=2.0.3
# Set to 1 when building on the Pi to get picamera2 (CSI Camera Module 3).
ARG WITH_PICAMERA2=0

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 \
        python3-pip \
        libusb-1.0-0 \
        v4l-utils \
        ffmpeg \
        ca-certificates \
        wget \
        gnupg \
    && rm -rf /var/lib/apt/lists/*

# Edge TPU runtime (community build, matching the TF version)
RUN wget -q -O /tmp/libedgetpu.deb \
        "https://github.com/feranick/libedgetpu/releases/download/${LIBEDGETPU_TAG}/libedgetpu1-std_${LIBEDGETPU_VERSION}.bookworm_${TARGETARCH}.deb" \
    && apt-get update \
    && apt-get install -y --no-install-recommends /tmp/libedgetpu.deb \
    && rm -f /tmp/libedgetpu.deb \
    && rm -rf /var/lib/apt/lists/*

# tflite-runtime + pycoral wheels for Python 3.11 (Google's official wheels stop at 3.9).
# numpy stays on 1.x (pycoral needs >=1.24.4); OpenCV headless - no GUI, preview is the MJPEG stream.
RUN case "${TARGETARCH}" in \
        amd64) WHEEL_ARCH=x86_64 ;; \
        arm64) WHEEL_ARCH=aarch64 ;; \
        *) echo "Unsupported arch: ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
    && python3 -m pip install \
        "numpy>=1.24.4,<2" \
        "opencv-python-headless==4.10.0.84" \
        "https://github.com/feranick/TFlite-builds/releases/download/v${TF_VERSION}/tflite_runtime-${TF_VERSION}-cp311-cp311-linux_${WHEEL_ARCH}.whl" \
        "https://github.com/feranick/pycoral/releases/download/${PYCORAL_TAG}/pycoral-${PYCORAL_VERSION}-cp311-cp311-linux_${WHEEL_ARCH}.whl" \
    && python3 -c "import numpy; assert int(numpy.__version__.split('.')[0]) < 2, numpy.__version__"

# Optional: picamera2 from the Raspberry Pi repository (Pi 5 only)
RUN if [ "${WITH_PICAMERA2}" = "1" ]; then \
        wget -q -O - https://archive.raspberrypi.com/debian/raspberrypi.gpg.key \
            | gpg --dearmor -o /usr/share/keyrings/raspberrypi.gpg \
        && echo "deb [signed-by=/usr/share/keyrings/raspberrypi.gpg] http://archive.raspberrypi.com/debian/ bookworm main" \
            > /etc/apt/sources.list.d/raspi.list \
        && apt-get update \
        && apt-get install -y --no-install-recommends python3-picamera2 \
        && rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app
COPY app /app/app

CMD ["python3", "-m", "app.main"]
