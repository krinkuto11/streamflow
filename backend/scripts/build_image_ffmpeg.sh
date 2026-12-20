#!/bin/sh
# Build the two command-line tools from the signed upstream release. Ubuntu
# supplies the external libraries in both the build and runtime stages.
set -eu
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
curl -fsSL --retry 4 --proto '=https' -o ffmpeg.tar.xz \
    https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz
echo '1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433  ffmpeg.tar.xz' | sha256sum -c -
tar -xJf ffmpeg.tar.xz --strip-components=1

# Keep RIST support using the system GnuTLS and Nettle libraries. Do not
# fall back to vendored libraries if a development package goes missing.
curl -fsSL --retry 4 --proto '=https' -o rist.tar.gz \
    https://code.videolan.org/rist/librist/-/archive/v0.2.20/librist-v0.2.20.tar.gz
echo '9e40eeb87f014790531ad41326cc271b930a65962e4b15231b301fc59b29fe31  rist.tar.gz' | sha256sum -c -
mkdir rist
tar -xzf rist.tar.gz --strip-components=1 -C rist
# 0.2.20 checks use_nettle in its public headers and use_gnutls in the
# library build. Enable both options so their declarations match.
meson setup rist/build rist --prefix=/usr/local --libdir=lib --buildtype=release \
    --wrap-mode=nodownload -Dtest=false -Dbuilt_tools=false -Dfallback_builtin=false \
    -Duse_mbedtls=false -Duse_gnutls=true -Duse_nettle=true
meson install -C rist/build --strip
ldconfig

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
# Record the two native builds in the installed package inventory and SBOM.
package() {
    mkdir -p "$1-pkg/DEBIAN" /out
    cat > "$1-pkg/DEBIAN/control" <<EOF
Package: streamflow-$1
Source: $1
Version: $2-0streamflow1
Architecture: $(dpkg --print-architecture)
Maintainer: StreamFlow <noreply@github.com>
Description: StreamFlow build of $1
Homepage: $3
EOF
    dpkg-deb --build --root-owner-group -Zgzip "$1-pkg" "/out/$1.deb"
}
install -Dm755 -t ffmpeg-pkg/usr/local/bin ffmpeg ffprobe
install -Dm644 -t ffmpeg-pkg/usr/share/doc/streamflow-ffmpeg COPYING.GPLv3 LICENSE.md
printf '%s\n' 'https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz' > ffmpeg-pkg/usr/share/doc/streamflow-ffmpeg/SOURCE
# Match the Ubuntu FFmpeg epoch so package tools compare upstream versions correctly.
package ffmpeg 7:9.1 https://ffmpeg.org/
mkdir -p librist-pkg/usr/local/lib
cp -a /usr/local/lib/librist.so.* librist-pkg/usr/local/lib/
install -Dm644 rist/COPYING librist-pkg/usr/share/doc/streamflow-librist/copyright
package librist 0.2.20 https://code.videolan.org/rist/librist
