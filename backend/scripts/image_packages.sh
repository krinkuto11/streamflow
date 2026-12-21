#!/bin/sh
# Shared by the production build and backend/Dockerfile.dev.
set -eu
export DEBIAN_FRONTEND=noninteractive
arch=$(dpkg --print-architecture)
case "$1" in
    python)
        set -- python3.11
        ;;
    media)
        set -- build-essential ca-certificates curl pkg-config xz-utils \
            libssl-dev libxml2-dev liblzma-dev libbz2-dev zlib1g-dev \
            cmake git patch meson ninja-build liblz4-dev libgnutls28-dev \
            nettle-dev libgmp-dev libdrm-dev libva-dev libvulkan-dev \
            ocl-icd-opencl-dev libx264-dev libx265-dev libdav1d-dev libaom-dev \
            libvpx-dev libunibreak-dev libfreetype-dev libfontconfig-dev libfribidi-dev \
            libharfbuzz-dev libopus-dev libsoxr-dev libmp3lame-dev libvorbis-dev \
            libwebp-dev libzimg-dev libopenjp2-7-dev
        if [ "$arch" = amd64 ]; then
            set -- "$@" nasm libvpl-dev libvdpau-dev
        fi
        ;;
    vision)
        set -- ca-certificates curl cmake ninja-build g++ pkg-config python3.11-dev python3.11-venv \
            libjpeg-turbo8-dev libpng-dev libwebp-dev zlib1g-dev
        ;;
    runtime)
        # Compose files through 2.10 override the image healthcheck with curl.
        set -- ca-certificates curl util-linux passwd \
            libssl3t64 libxml2-16 liblzma5 libbz2-1.0 zlib1g liblz4-1 \
            libgnutls30t64 libnettle8t64 libhogweed6t64 libgmp10 \
            libdrm2 libva2 libva-drm2 libva-x11-2 mesa-libgallium libvulkan1 \
            ocl-icd-libopencl1 libx264-165 libx265-215 libdav1d7 libaom3 libvpx12 \
            libunibreak6 libfreetype6 libfontconfig1 libfribidi0 libharfbuzz0b \
            libopus0 libsoxr0 libmp3lame0 libvorbisenc2 libvorbis0a libzimg2 \
            libwebp7 libwebpmux3 libwebpdemux2 libjpeg-turbo8 libpng16-16t64 \
            libopenjp2-7 libstdc++6
        if [ "$arch" = amd64 ]; then
            set -- "$@" libvpl2 libmfx-gen1.2 libvdpau1 intel-media-va-driver i965-va-driver
        fi
        ;;
    *) echo "Unknown image stage" >&2; exit 1 ;;
esac
apt-get update
if [ "$1" = python3.11 ]; then
    apt-get -y --no-install-recommends upgrade
    apt-get -y --no-install-recommends install ca-certificates
    # Limit the external repository to the existing Python 3.11 runtime.
    echo 'deb [signed-by=/etc/apt/keyrings/deadsnakes.asc] https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu resolute main' \
        > /etc/apt/sources.list.d/deadsnakes.list
    printf '%s\n' 'Package: python3.11* libpython3.11*' 'Pin: origin ppa.launchpadcontent.net' 'Pin-Priority: 500' \
        '' 'Package: *' 'Pin: origin ppa.launchpadcontent.net' 'Pin-Priority: -1' > /etc/apt/preferences.d/deadsnakes
    apt-get update
fi
apt-get -y --no-install-recommends install "$@"
rm -rf /var/lib/apt/lists/*
