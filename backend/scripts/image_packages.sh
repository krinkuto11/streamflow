#!/bin/sh
# Shared by the production build and backend/Dockerfile.dev.
set -eu
export DEBIAN_FRONTEND=noninteractive
arch=$(dpkg --print-architecture)
case "$1" in
    media)
        set -- build-essential ca-certificates curl pkg-config xz-utils \
            libssl-dev libxml2-dev liblzma-dev libbz2-dev zlib1g-dev \
            libsrt-openssl-dev librist-dev libdrm-dev libva-dev libvulkan-dev \
            ocl-icd-opencl-dev libx264-dev libx265-dev libdav1d-dev libaom-dev \
            libvpx-dev libass-dev libfreetype-dev libfontconfig-dev libfribidi-dev \
            libharfbuzz-dev libopus-dev libsoxr-dev libmp3lame-dev libvorbis-dev \
            libwebp-dev libzimg-dev libopenjp2-7-dev
        if [ "$arch" = amd64 ]; then
            set -- "$@" nasm libvpl-dev libvdpau-dev
        fi
        ;;
    vision)
        set -- ca-certificates curl cmake ninja-build g++ pkg-config \
            libjpeg62-turbo-dev libpng-dev libwebp-dev zlib1g-dev
        ;;
    runtime)
        set -- ca-certificates curl util-linux passwd \
            libssl3t64 libxml2 liblzma5 libbz2-1.0 zlib1g libsrt1.5-openssl librist4 \
            libdrm2 libva2 libva-drm2 libva-x11-2 mesa-va-drivers libvulkan1 \
            ocl-icd-libopencl1 libx264-164 libx265-215 libdav1d7 libaom3 libvpx9 \
            libass9 libfreetype6 libfontconfig1 libfribidi0 libharfbuzz0b \
            libopus0 libsoxr0 libmp3lame0 libvorbisenc2 libvorbis0a libzimg2 \
            libwebp7 libwebpmux3 libwebpdemux2 libjpeg62-turbo libpng16-16t64 \
            libopenjp2-7 libstdc++6
        if [ "$arch" = amd64 ]; then
            set -- "$@" libvpl2 libmfx-gen1.2 libvdpau1 intel-media-va-driver i965-va-driver
        fi
        ;;
    *) echo "Unknown image stage" >&2; exit 1 ;;
esac
apt-get update
apt-get -y --no-install-recommends upgrade
apt-get -y --no-install-recommends install "$@"
rm -rf /var/lib/apt/lists/*
