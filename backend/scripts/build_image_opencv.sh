#!/bin/sh
# StreamFlow reads logo files and screenshots. FFmpeg handles video separately.
set -eu

source_url=https://files.pythonhosted.org/packages/6b/51/33b8c7255f3bdd920d6238aa478faf1e2136d5a51f17d826c13902ca7195/opencv_python_headless-5.1.0.95.tar.gz
release=${source_url##*-}
version=${release%.tar.gz}+streamflow.imageonly

verify() {
    python3 -I -B - "$version" <<'PY'
from importlib.metadata import distribution
from pathlib import Path
import sys

import cv2
import numpy as np

if cv2.__version__ != "5.1.0" or hasattr(cv2, "VideoCapture"):
    raise SystemExit("Expected the image-only OpenCV 5.1.0 binding")

dist = distribution("opencv-python-headless")
files = {item.name for item in dist.files or [] if item.locate().is_file()}
if dist.version != sys.argv[1] or not {Path(cv2.__file__).name, "LICENSE", "RECORD"} <= files:
    raise SystemExit("Missing or incorrect OpenCV distribution metadata")

# Exercise the logo cache formats, transparency and the matching primitives.
logo = np.zeros((48, 64, 4), dtype=np.uint8)
logo[8:40, 16:48] = (32, 96, 224, 255)
for ext in (".png", ".jpg", ".gif", ".webp"):
    image = logo if ext == ".png" else logo[:, :, :3]
    ok, encoded = cv2.imencode(ext, image)
    decoded = cv2.imdecode(encoded, cv2.IMREAD_UNCHANGED) if ok else None
    if decoded is None or decoded.shape[:2] != logo.shape[:2]:
        raise SystemExit(f"Cannot round-trip {ext}")
    if ext == ".png" and not np.array_equal(decoded, logo):
        raise SystemExit("PNG alpha channel was lost")

gray = cv2.cvtColor(logo, cv2.COLOR_BGRA2GRAY)
edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 20, 60)
contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
scores = cv2.matchTemplate(gray, gray[4:44, 12:52], cv2.TM_CCOEFF_NORMED)
if not contours or cv2.minMaxLoc(scores)[1] < 0.99:
    raise SystemExit("OpenCV logo matching failed")
print("Verified image-only OpenCV", dist.version)
PY
}

if [ "${1:-}" = verify ]; then
    verify
    exit 0
fi

# The PyPI wheels bundle another FFmpeg. Build from the upstream source archive.
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
curl -fsSL --retry 4 --proto '=https' -o source.tar.gz "$source_url"
echo '9002add14b121b9a0d64dcaff48e5cac69a7987efcf2847f7db075c2d3b9633b  source.tar.gz' | sha256sum -c -
tar -xzf source.tar.gz --strip-components=1

cmake -S opencv -B build -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DCPU_DISPATCH= \
    -DBUILD_LIST=core,imgproc,imgcodecs,python3 -DBUILD_opencv_python3=ON \
    -DPYTHON3_EXECUTABLE="$(command -v python3)" -DOPENCV_SKIP_PYTHON_LOADER=ON \
    -DOPENCV_PYTHON3_INSTALL_PATH="$(python3 -c 'import sysconfig; print(sysconfig.get_path("platlib"))')" \
    -DBUILD_TESTS=OFF -DBUILD_PERF_TESTS=OFF -DBUILD_EXAMPLES=OFF -DBUILD_opencv_apps=OFF \
    -DWITH_FFMPEG=OFF -DWITH_GSTREAMER=OFF -DBUILD_opencv_videoio=OFF \
    -DWITH_IPP=OFF -DWITH_ITT=OFF -DWITH_OPENCL=OFF -DWITH_LAPACK=OFF \
    -DWITH_KLEIDICV=OFF -DWITH_CAROTENE=OFF -DWITH_PROTOBUF=OFF -DWITH_FLATBUFFERS=OFF \
    -DWITH_IMGCODEC_HDR=OFF -DWITH_IMGCODEC_SUNRASTER=OFF -DWITH_IMGCODEC_PXM=OFF -DWITH_IMGCODEC_PFM=OFF \
    -DWITH_AVIF=OFF -DWITH_OPENEXR=OFF -DWITH_OPENJPEG=OFF -DWITH_JASPER=OFF -DWITH_TIFF=OFF
cmake --build build --target opencv_python3 --parallel "${CMAKE_BUILD_PARALLEL_LEVEL:-4}"
cmake --install build --component python --strip

# CMake installs only the extension. Record this local build for Python and SBOM tools.
python3 -I -B - "$version" "$source_url" <<'PY'
from base64 import urlsafe_b64encode
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
import csv
import sys

import cv2

version, source = sys.argv[1:]
binding = Path(cv2.__file__)
root = binding.parent
info = root / f"opencv_python_headless-{version}.dist-info"
license_file = info / "licenses" / "LICENSE"
license_file.parent.mkdir(parents=True)
copyfile("opencv/LICENSE", license_file)
metadata = info / "METADATA"
metadata.write_text(f"""Metadata-Version: 2.4
Name: opencv-python-headless
Version: {version}
Summary: StreamFlow image-only build of OpenCV without video I/O or FFmpeg
Project-URL: Source, {source}
License-Expression: Apache-2.0
License-File: LICENSE
Requires-Dist: numpy>=2
""", encoding="utf-8")

record = info / "RECORD"
with record.open("w", newline="", encoding="utf-8") as output:
    writer = csv.writer(output)
    for path in (binding, metadata, license_file):
        digest = urlsafe_b64encode(sha256(path.read_bytes()).digest()).decode().rstrip("=")
        writer.writerow((path.relative_to(root), f"sha256={digest}", path.stat().st_size))
    writer.writerow((record.relative_to(root), "", ""))
PY
verify
