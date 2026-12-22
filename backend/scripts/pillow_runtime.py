"""Exclude Pillow's unused native ImageMath extension for CVE-2026-137940."""

import sys
import sysconfig
from base64 import urlsafe_b64encode
from hashlib import sha256
from importlib.machinery import EXTENSION_SUFFIXES
from importlib.metadata import distribution
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path


def pillow_installation():
    if sys.prefix == sys.base_prefix or not sys.flags.isolated or not sys.dont_write_bytecode:
        raise SystemExit("Use python -I -B inside a dedicated StreamFlow virtual environment")
    dist = distribution("Pillow")
    if dist.version != "13.0.0":
        raise SystemExit(f"Review and retire the ImageMath mitigation for Pillow {dist.version}")

    package = Path(dist.locate_file("PIL")).resolve(strict=True)
    site = Path(sysconfig.get_path("platlib")).resolve(strict=True)
    if package != site / "PIL" or not package.is_relative_to(Path(sys.prefix).resolve()):
        raise SystemExit("Unexpected Pillow installation outside the virtual environment")
    return dist, package


def remove():
    dist, package = pillow_installation()
    names = {f"PIL/_imagingmath{suffix}" for suffix in EXTENSION_SUFFIXES}
    entries = [item for item in dist.files or [] if item.as_posix() in names]
    if len(entries) != 1:
        raise SystemExit("Expected exactly one native ImageMath extension in Pillow's RECORD")
    path, recorded = package / entries[0].name, entries[0].hash
    if path.is_symlink() or not path.is_file() or not recorded or recorded.mode != "sha256":
        raise SystemExit("Expected a regular, hashed ImageMath extension")
    digest = urlsafe_b64encode(sha256(path.read_bytes()).digest()).decode().rstrip("=")
    if digest != recorded.value:
        raise SystemExit("ImageMath extension does not match Pillow's RECORD")
    path.unlink()
    print(f"Removed Pillow 13.0.0 {path.name}")


def verify():
    _, package = pillow_installation()
    extensions = (package / f"_imagingmath{suffix}" for suffix in EXTENSION_SUFFIXES)
    if any(p.exists() or p.is_symlink() for p in extensions) or find_spec("PIL._imagingmath") is not None:
        raise SystemExit("Native ImageMath extension is still present")

    import imagehash
    from PIL import Image

    frame = Image.new("RGB", (32, 32))
    frame.paste((255, 255, 255), (4, 8, 24, 28))
    for fmt in ("JPEG", "PNG"):
        with BytesIO() as data:
            frame.save(data, format=fmt)
            data.seek(0)
            with Image.open(data) as decoded:
                decoded.load()
                if decoded.format != fmt or decoded.size != frame.size:
                    raise SystemExit(f"Unexpected {fmt} frame")
                for digest in (imagehash.phash, imagehash.average_hash, imagehash.dhash, imagehash.whash):
                    if digest(decoded).hash.shape != (8, 8):
                        raise SystemExit(f"{fmt} failed {digest.__name__}")
    print("Verified JPEG, PNG and four frame hashes without native ImageMath")


if __name__ == "__main__":
    if sys.argv[1:] == ["remove"]:
        remove()
    elif sys.argv[1:] == ["verify"]:
        verify()
    else:
        raise SystemExit("Usage: python -I -B pillow_runtime.py {remove|verify}")
