ARG BASE_IMAGE=ubuntu:22.04@sha256:0199853f6d6b20b0424f3c5694a72a62764f01e6a771b1eb48a4197848986c7e
FROM ${BASE_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    software-properties-common gpg-agent ca-certificates curl file git build-essential cmake ninja-build \
    dpkg-dev desktop-file-utils patchelf libfuse2 pulseaudio-utils libpulse0 \
    xvfb xauth libxcb-cursor0 libxcb-icccm4 libxcb-util1 libxcb-image0 \
    libxcb-keysyms1 libxcb-randr0 libxcb-render0 libxcb-render-util0 \
    libxcb-shape0 libxcb-shm0 libxcb-sync1 libxcb-xfixes0 libxcb-xkb1 \
    libxkbcommon0 libxkbcommon-x11-0 libx11-6 libx11-xcb1 libxrender1 \
    libxi6 libxext6 libgl1 libegl1 libdbus-1-3 libfontconfig1 libglib2.0-0 \
    libwayland-client0 libwayland-cursor0 libwayland-egl1 libgtk-3-0 \
    libcairo2 libcairo-gobject2 libatk1.0-0 libgdk-pixbuf-2.0-0 \
    libpango-1.0-0 libpangocairo-1.0-0 libharfbuzz0b libtiff5 \
    && add-apt-repository ppa:deadsnakes/ppa \
    && apt-get update \
    && apt-get install -y --no-install-recommends python3.11 python3.11-dev python3.11-venv \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace
ENTRYPOINT ["bash", "packaging/build-linux.sh", "--inside-container"]
