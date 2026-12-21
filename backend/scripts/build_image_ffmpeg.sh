#!/bin/sh
# Build the command-line tools and their pinned media dependencies.
set -eu
if [ "${1:-}" = verify ]; then
    test "$(command -v curl)" = /usr/bin/curl
    curl --version | grep -F 'curl 8.24.0 '
    curl --version | grep -x 'Protocols: http https'
    test -s /usr/share/doc/streamflow-curl/copyright
    test -s /usr/share/doc/streamflow-curl/SOURCE
    # Check the libraries selected by the loader in the final runtime.
    for tool in ffmpeg ffprobe; do
        "$tool" -version | grep -F "$tool version 9.1 "
        ldd "$(command -v "$tool")" | grep -F 'libsrt.so.1.5 => /usr/local/lib/libsrt.so.1.5'
        ldd "$(command -v "$tool")" | grep -F 'libass.so.9 => /usr/local/lib/libass.so.9'
        ldd "$(command -v "$tool")" | grep -F 'libcjson.so.1 => /usr/local/lib/libcjson.so.1'
    done
    python3 -I -B - <<'PY'
from ctypes import CDLL

if CDLL("libsrt.so.1.5").srt_getversion() != 0x010507:
    raise SystemExit("Expected SRT 1.5.7")
if CDLL("libass.so.9").ass_library_version() != 0x01705000:
    raise SystemExit("Expected libass 0.17.5")
PY
    for protocol in rist srt; do
        ffmpeg -hide_banner -protocols | grep -w "$protocol"
    done
    ffmpeg -hide_banner -filters | grep -w subtitles
    exit 0
fi

script_dir=$(dirname "$(realpath "$0")")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"

download() {
    curl -fsSL --retry 4 --proto '=https' -o "$1" "$2"
    printf '%s  %s\n' "$3" "$1" | sha256sum -c -
}

# Upstream release/9.1, 2026-12-17. Apply the remaining upstream fixes in
# order. One patch also edits the newer manual, which we do not build.
ffmpeg_ref=7b146437302f8fa39c94e26a088cc1b9ca0483fc
ffmpeg_src="https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/$ffmpeg_ref"
download ffmpeg.tar.gz "$ffmpeg_src" af45dfc68d3d1c63fdbe2822210ff13ddcd929072caf61d7cdfc14f0b8605a77
tar -xzf ffmpeg.tar.gz --strip-components=1
test "$(cat RELEASE)" = 9.1
test "$(wc -l < "$script_dir/ffmpeg-backports.txt")" -eq 34
while read -r cve commit digest; do
    download "$cve-$commit.patch" "https://github.com/FFmpeg/FFmpeg/commit/$commit.patch" "$digest"
    git apply --exclude=doc/filters.texi "$cve-$commit.patch"
done < "$script_dir/ffmpeg-backports.txt"

# FFmpeg #26813. The 9.1 runner predates -coverage and the newer FATE
# targets. Adapt only the patch context, then verify the exact test source.
download regression.patch https://github.com/FFmpeg/FFmpeg/commit/a6e9c950d7ca1bba1d137795ffaf3d63366a5a95.patch \
    74abfe23425da5b9c45bb9c2e54439875fa2ec0e7e2f99969617dd505c4a5d3d
sed '/^     int coverage;$/d
     /^ .*Set up each conversion/,/^ .*MD5 of the per-conversion lines/d
     /^ .*"-coverage"/,/^ .*opts->coverage =/d' regression.patch > regression-9.1.patch
git apply --recount --include=libswscale/tests/swscale.c regression-9.1.patch
sed -i '/^#include "libswscale\/format.h"$/a #include "libswscale/swscale_internal.h"' libswscale/tests/swscale.c
echo '2a70318d51825e798e871332cf2415d75993af31fa45af225a896464931a353e  libswscale/tests/swscale.c' | sha256sum -c -

# Install shared libraries under /usr/local so both tools use the same
# implementations. Keep encryption and subtitle shaping enabled.
download srt.tar.gz https://codeload.github.com/Haivision/srt/tar.gz/refs/tags/v1.5.7 \
    017cd1e437ef2073a4dd10ddf7b55e86bc3d6ebac0393d13bd22f6a57055d32b
mkdir srt
tar -xzf srt.tar.gz --strip-components=1 -C srt
cmake -S srt -B srt/build -G Ninja -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX=/usr/local -DCMAKE_INSTALL_LIBDIR=lib \
    -DENABLE_APPS=OFF -DENABLE_STATIC=OFF -DENABLE_SHARED=ON \
    -DENABLE_ENCRYPTION=ON -DUSE_ENCLIB=openssl-evp
cmake --build srt/build --parallel "${FFMPEG_BUILD_JOBS:-4}"
cmake --install srt/build --strip
pkg-config --exact-version=1.5.7 srt

download ass.tar.xz https://github.com/libass/libass/releases/download/0.17.5/libass-0.17.5.tar.xz \
    2dca25c0e0c837ddf00b52011b3f82cac1e4ddd3ad018227806b0c2288864acc
mkdir ass
tar -xJf ass.tar.xz --strip-components=1 -C ass
# The release's Autotools build exports the versioned shared-library ABI.
(
    cd ass
    ./configure --prefix=/usr/local --libdir=/usr/local/lib --enable-shared \
        --disable-static --enable-fontconfig --enable-libunibreak --enable-asm
    make -j"${FFMPEG_BUILD_JOBS:-4}"
    make install-strip
)
pkg-config --exact-version=0.17.5 libass

# RIST needs the cJSON core library. Rebuild Debian's security fixes from
# source against our base image and leave the separate utilities out.
cjson_src=https://snapshot.debian.org/archive/debian/20261201T000000Z/pool/main/c/cjson
download cjson.tar.gz "$cjson_src/cjson_1.7.19.orig.tar.gz" \
    7fa616e3046edfa7a28a32d5f9eacfd23f92900fe1f8ccd988c1662f30454562
download cjson.debian.tar.xz "$cjson_src/cjson_1.7.19-4.debian.tar.xz" \
    2aa74c84876dc1b355640771667ba17b5561ec7d12342f951e8ccc266299079c
mkdir cjson
tar -xzf cjson.tar.gz --strip-components=1 -C cjson
tar -xJf cjson.debian.tar.xz -C cjson
while IFS= read -r change; do
    patch --batch --forward --fuzz=0 -p1 -d cjson < "cjson/debian/patches/$change"
done < cjson/debian/patches/series
cmake -S cjson -B cjson/build -G Ninja -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX=/usr/local -DCMAKE_INSTALL_LIBDIR=lib \
    -DBUILD_SHARED_LIBS=ON -DENABLE_CJSON_UTILS=OFF -DENABLE_CJSON_TEST=ON
cmake --build cjson/build --parallel "${FFMPEG_BUILD_JOBS:-4}"
ctest --test-dir cjson/build --output-on-failure --no-tests=error
cmake --install cjson/build --strip
pkg-config --exact-version=1.7.19 libcjson

# Keep RIST support using the system GnuTLS and Nettle libraries. Do not
# fall back to vendored libraries if a development package goes missing.
download rist.tar.gz https://code.videolan.org/rist/librist/-/archive/v0.2.20/librist-v0.2.20.tar.gz \
    9e40eeb87f014790531ad41326cc271b930a65962e4b15231b301fc59b29fe31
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
    download headers.tar.gz https://codeload.github.com/FFmpeg/nv-codec-headers/tar.gz/refs/tags/n13.0.19.0 \
        86d15d1a7c0ac73a0eafdfc57bebfeba7da8264595bf531cf4d8db1c22940116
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
make -j"${FFMPEG_BUILD_JOBS:-4}" ffmpeg ffprobe libswscale/tests/swscale
libswscale/tests/swscale -v 16 -scaler_params 1
# Record the native builds in the installed package inventory and SBOM.
package() {
    mkdir -p "$1-pkg/DEBIAN" /out
    cat > "$1-pkg/DEBIAN/control" <<EOF
Package: streamflow-$1
Source: $1
Version: $2
Architecture: $(dpkg --print-architecture)
Maintainer: StreamFlow <noreply@github.com>
Description: StreamFlow build of $1
Homepage: $3
EOF
    dpkg-deb --build --root-owner-group -Zgzip "$1-pkg" "/out/$1.deb"
}
install -Dm755 -t ffmpeg-pkg/usr/local/bin ffmpeg ffprobe
install -Dm644 -t ffmpeg-pkg/usr/share/doc/streamflow-ffmpeg COPYING.GPLv3 LICENSE.md
printf '%s\n' "$ffmpeg_src" > ffmpeg-pkg/usr/share/doc/streamflow-ffmpeg/SOURCE
install -Dm644 -t ffmpeg-pkg/usr/share/doc/streamflow-ffmpeg "$script_dir/ffmpeg-backports.txt"
# Match the Ubuntu FFmpeg epoch so package tools compare upstream versions correctly.
package ffmpeg 7:9.1+git20261217.7b14643-0streamflow2 https://ffmpeg.org/
mkdir -p srt-pkg/usr/local/lib libass-pkg/usr/local/lib
cp -a /usr/local/lib/libsrt.so.* srt-pkg/usr/local/lib/
install -Dm644 srt/LICENSE srt-pkg/usr/share/doc/streamflow-srt/copyright
package srt 1.5.7-0streamflow1 https://github.com/Haivision/srt
cp -a /usr/local/lib/libass.so.* libass-pkg/usr/local/lib/
install -Dm644 ass/COPYING libass-pkg/usr/share/doc/streamflow-libass/copyright
package libass 1:0.17.5-0streamflow1 https://github.com/libass/libass
mkdir -p cjson-pkg/usr/local/lib
cp -a /usr/local/lib/libcjson.so.* cjson-pkg/usr/local/lib/
install -Dm644 cjson/LICENSE cjson-pkg/usr/share/doc/streamflow-cjson/copyright
install -Dm644 cjson/debian/patches/series cjson-pkg/usr/share/doc/streamflow-cjson/series
package cjson 1.7.19-4+streamflow1 https://github.com/DaveGamble/cJSON
mkdir -p librist-pkg/usr/local/lib
cp -a /usr/local/lib/librist.so.* librist-pkg/usr/local/lib/
install -Dm644 rist/COPYING librist-pkg/usr/share/doc/streamflow-librist/copyright
package librist 0.2.20-0streamflow1 https://code.videolan.org/rist/librist

# Older Compose files use curl -f for the HTTP healthcheck. Build the actual
# CLI with its own libcurl and the same system OpenSSL and zlib as the runtime.
# This keeps Kerberos, LDAP and RTMP dependencies out of the final image.
curl_src=https://curl.se/download/curl-8.24.0.tar.xz
download curl.tar.xz "$curl_src" \
    fc2186817a3966cc99567da5d7284bcd5ed0538d654a634f666ebeeeebe4b174
mkdir curl-cli
tar -xJf curl.tar.xz --strip-components=1 -C curl-cli
(
    cd curl-cli
    ./configure --disable-shared --enable-static --with-openssl \
        --with-ca-bundle=/etc/ssl/certs/ca-certificates.crt \
        --disable-docs --disable-manual --disable-cookies --without-libpsl \
        --without-brotli --without-zstd --without-libidn2 --without-nghttp2 \
        --disable-kerberos-auth --disable-negotiate-auth --disable-ldap --disable-ldaps \
        --disable-ftp --disable-file --disable-ipfs --disable-rtsp --disable-dict \
        --disable-telnet --disable-tftp --disable-pop3 --disable-imap --disable-smtp \
        --disable-gopher --disable-mqtt --disable-websockets
    make -j"${FFMPEG_BUILD_JOBS:-4}"
)
install -Ds -m755 curl-cli/src/curl curl-pkg/usr/bin/curl
install -Dm644 curl-cli/COPYING curl-pkg/usr/share/doc/streamflow-curl/copyright
printf '%s\n' "$curl_src" > curl-pkg/usr/share/doc/streamflow-curl/SOURCE
package curl 8.24.0-0streamflow1 https://curl.se/
