# Production and development use the same Python, FFmpeg and OpenCV builds.
FROM python:3.11-slim-trixie@sha256:d53230baf257e695b3d3096b8bfe47bb24ebde171eb74b9d3c5164cf017849cf AS base
ENV PATH="/opt/streamflow-venv/bin:${PATH}" \
    NVIDIA_VISIBLE_DEVICES="" \
    NVIDIA_DRIVER_CAPABILITIES=compute,video,utility
COPY backend/scripts/image_packages.sh /tmp/
RUN sed -i 's/\r$//' /tmp/image_packages.sh

FROM base AS media
RUN sh /tmp/image_packages.sh media
COPY backend/scripts/build_image_ffmpeg.sh /tmp/
RUN sed -i 's/\r$//' /tmp/build_image_ffmpeg.sh && sh /tmp/build_image_ffmpeg.sh

FROM base AS vision
RUN sh /tmp/image_packages.sh vision && python3 -m venv /opt/streamflow-venv
COPY backend/requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
COPY backend/scripts/build_image_opencv.sh /tmp/
RUN sed -i 's/\r$//' /tmp/build_image_opencv.sh && sh /tmp/build_image_opencv.sh

FROM base AS runtime
# util-linux provides setpriv for the container entrypoint.
RUN sh /tmp/image_packages.sh runtime && command -v setpriv && rm /tmp/image_packages.sh
COPY --from=media /out/ /usr/local/
COPY --from=vision /opt/streamflow-venv /opt/streamflow-venv
WORKDIR /app

# Test the final shared libraries without requiring a GPU on the builder.
RUN --mount=type=bind,from=vision,source=/tmp/build_image_opencv.sh,target=/tmp/verify.sh \
    set -eu; \
    python3 -m pip check; \
    python3 -c "import imutils, sys; assert sys.version_info[:2] == (3, 11)"; \
    sh /tmp/verify.sh verify; \
    ffmpeg -version | grep -F 'ffmpeg version 9.1 '; \
    ffprobe -version | grep -F 'ffprobe version 9.1 '; \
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
    CMD curl -fsS "http://127.0.0.1:${API_PORT:-5000}/api/health" >/dev/null || exit 1

# Use entrypoint script to start Flask API
ENTRYPOINT ["/app/entrypoint.sh"]

