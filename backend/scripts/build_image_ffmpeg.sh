#!/bin/sh
# Build the two command-line tools from the signed upstream release. Debian
# supplies the external libraries in both the build and runtime stages.
set -eu
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
curl -fsSL --retry 4 --proto '=https' -o ffmpeg.tar.xz \
    https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz
echo '1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433  ffmpeg.tar.xz' | sha256sum -c -
tar -xJf ffmpeg.tar.xz --strip-components=1

set --
if [ "$(dpkg --print-architecture)" = amd64 ]; then
    curl -fsSL --retry 4 --proto '=https' -o headers.tar.gz \
        https://codeload.github.com/FFmpeg/nv-codec-headers/tar.gz/refs/tags/n13.0.19.0
    echo '86d15d1a7c0ac73a0eafdfc57bebfeba7da8264595bf531cf4d8db1c22940116  headers.tar.gz' | sha256sum -c -
    mkdir headers
    tar -xzf headers.tar.gz --strip-components=1 -C headers
    make -C headers install PREFIX=/usr/local
    set -- --enable-ffnvcodec --enable-cuda --enable-cuvid --enable-nvdec \
        --enable-nvenc --enable-libvpl --enable-vdpau
fi
./configure --disable-debug --disable-doc --disable-ffplay --disable-autodetect \
    --enable-gpl --enable-version3 --enable-openssl --enable-libxml2 \
    --enable-zlib --enable-lzma --enable-bzlib --enable-libsrt --enable-librist \
    --enable-libdrm --enable-vaapi --enable-opencl --enable-vulkan \
    --enable-libx264 --enable-libx265 --enable-libdav1d --enable-libaom --enable-libvpx \
    --enable-libass --enable-libfreetype --enable-libfontconfig --enable-libfribidi \
    --enable-libharfbuzz --enable-libopus --enable-libsoxr --enable-libmp3lame \
    --enable-libvorbis --enable-libwebp --enable-libzimg --enable-libopenjpeg "$@"
make -j"${FFMPEG_BUILD_JOBS:-4}" ffmpeg ffprobe
install -Dm755 -t /out/bin ffmpeg ffprobe
install -Dm644 -t /out/share/licenses/ffmpeg COPYING.GPLv3 LICENSE.md
printf '%s\n' 'https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz' > /out/share/licenses/ffmpeg/SOURCE
