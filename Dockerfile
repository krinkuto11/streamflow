# Production and development use the same Python, FFmpeg and OpenCV builds.
FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd AS base
ENV PATH="/opt/streamflow-venv/bin:${PATH}" \
    NVIDIA_VISIBLE_DEVICES="" \
    NVIDIA_DRIVER_CAPABILITIES=compute,video,utility
COPY backend/scripts/image_packages.sh /tmp/
RUN sed -i 's/\r$//' /tmp/image_packages.sh

FROM base AS media
RUN sh /tmp/image_packages.sh media
COPY backend/scripts/build_image_ffmpeg.sh /tmp/
COPY backend/scripts/ffmpeg-backports.txt /tmp/
RUN sed -i 's/\r$//' /tmp/build_image_ffmpeg.sh /tmp/ffmpeg-backports.txt && sh /tmp/build_image_ffmpeg.sh

FROM base AS python
# Launchpad deadsnakes PPA signing key F23C5A6CF475977595C89F51BA6932366A755776
COPY backend/scripts/deadsnakes.asc /etc/apt/keyrings/deadsnakes.asc
RUN sed -i 's/\r$//' /etc/apt/keyrings/deadsnakes.asc \
    && echo 'a49e51890d901a905c0399f0d66fe26191450b6c9266c0b567715f055d8afe69  /etc/apt/keyrings/deadsnakes.asc' | sha256sum -c - \
    && sh /tmp/image_packages.sh python

FROM python AS vision
RUN sh /tmp/image_packages.sh vision && python3.11 -m venv /opt/streamflow-venv
COPY backend/requirements-bootstrap.lock .
RUN python3 -m pip install --no-cache-dir --require-hashes -r requirements-bootstrap.lock
COPY backend/requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
COPY backend/scripts/build_image_opencv.sh /tmp/
RUN sed -i 's/\r$//' /tmp/build_image_opencv.sh && sh /tmp/build_image_opencv.sh

# Exclude the unused native Pillow ImageMath extension before copying the venv.
COPY backend/scripts/pillow_runtime.py /tmp/pillow_runtime.py
RUN python3 -I -B /tmp/pillow_runtime.py remove

FROM python AS runtime
# Ubuntu ships a standalone Pebble binary. Both entrypoints run Python directly.
ENTRYPOINT []
RUN rm -f /usr/bin/pebble && rm -rf /var/lib/pebble
# util-linux provides setpriv for the container entrypoint.
RUN sh /tmp/image_packages.sh runtime && command -v setpriv && rm /tmp/image_packages.sh
# Ubuntu excludes most documentation by default. Retain the source records,
# license files and ordered patch lists for our own packages.
RUN --mount=type=bind,from=media,source=/out,target=/tmp/cli \
    dpkg --path-include='/usr/share/doc/streamflow-*/*' -i /tmp/cli/*.deb \
    && test -s /usr/share/doc/streamflow-ffmpeg/COPYING.GPLv3 \
    && test -s /usr/share/doc/streamflow-ffmpeg/LICENSE.md \
    && test -s /usr/share/doc/streamflow-ffmpeg/SOURCE \
    && test -s /usr/share/doc/streamflow-ffmpeg/ffmpeg-backports.txt \
    && test -s /usr/share/doc/streamflow-cjson/series \
    && ldconfig
COPY --from=vision /opt/streamflow-venv /opt/streamflow-venv
RUN --mount=type=bind,from=vision,source=/tmp/pillow_runtime.py,target=/tmp/pillow_runtime.py \
    python3 -I -B /tmp/pillow_runtime.py verify
WORKDIR /app

# Test the final shared libraries without requiring a GPU on the builder.
RUN --mount=type=bind,from=vision,source=/tmp/build_image_opencv.sh,target=/tmp/verify.sh \
    --mount=type=bind,from=media,source=/tmp/build_image_ffmpeg.sh,target=/tmp/media.sh \
    set -eu; \
    python3 -m pip check; \
    python3 -c "import imutils, sys; assert sys.version_info[:2] == (3, 11)"; \
    sh /tmp/verify.sh verify; \
    sh /tmp/media.sh verify; \
    ffmpeg -hide_banner -hwaccels | grep -x vaapi; \
    if [ "$(dpkg --print-architecture)" = amd64 ]; then \
        ffmpeg -hide_banner -hwaccels | grep -x cuda; \
        ffmpeg -hide_banner -hwaccels | grep -x qsv; \
    fi; \
    ffmpeg -v error -f lavfi -i testsrc2=s=128x72:d=1 -f lavfi -i anullsrc=d=1 \
        -vf blackdetect,freezedetect -af silencedetect -c:v libx264 -c:a aac /tmp/check.mp4; \
    ffprobe -v error -show_entries stream=codec_name /tmp/check.mp4 | grep -x codec_name=h264; \
    rm /tmp/check.mp4

# Copy backend application code
COPY backend/ ./

# Copy pre-built frontend to static directory
COPY frontend/build ./static

# Create necessary directories
# data directory will be mounted as volume for persistence
RUN mkdir -p csv logs data

# The entrypoint prepares mounted paths as root, then drops to this account.
RUN groupadd --gid 10001 streamflow \
    && useradd --uid 10001 --gid 10001 --home-dir /app --no-create-home --shell /usr/sbin/nologin streamflow

# Set environment variable for config directory
ENV CONFIG_DIR=/app/data
ENV PUID=99
ENV PGID=100
ENV STREAMFLOW_RUN_AS_ROOT=false

# Normalize line endings for Windows build contexts and set permissions for entrypoint
RUN sed -i 's/\r$//' entrypoint.sh && chmod +x entrypoint.sh

# Create default configuration files in the data directory
RUN python3 apps/core/create_default_configs.py

# Expose the Flask port
EXPOSE 5000

# Health check for Flask API
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD ["python3", "scripts/healthcheck.py"]

# Use entrypoint script to start Flask API
ENTRYPOINT ["/app/entrypoint.sh"]

