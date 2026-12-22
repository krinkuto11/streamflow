import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"


def test_dockerfile_uses_the_direct_entrypoint_without_bundled_services():
    content = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "supervisor" not in content.lower()
    assert "redis-server" not in content.lower()
    assert 'ENTRYPOINT ["/app/entrypoint.sh"]' in content
    assert "util-linux" in content
    assert "rm -f /usr/bin/pebble" in content
    assert "--require-hashes -r requirements-bootstrap.lock" in content
    assert "ENV PUID=99" in content
    assert "ENV PGID=100" in content
    assert "ENV STREAMFLOW_RUN_AS_ROOT=false" in content


def test_dockerfile_installs_the_hashed_production_lock():
    content = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "COPY backend/requirements.lock ." in content
    assert "pip install --no-cache-dir --require-hashes -r requirements.lock" in content
    assert "COPY backend/requirements.txt ." not in content


def test_image_excludes_opencv_wheels_from_runtime_dependencies():
    for filename in ("requirements-runtime.txt", "requirements.lock"):
        requirements = (BACKEND_DIR / filename).read_text(encoding="utf-8")
        assert not re.search(r"^opencv[-_]", requirements, re.MULTILINE | re.IGNORECASE)

    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "build_image_opencv.sh" in dockerfile


def test_standalone_and_ci_opencv_match_the_image_source_release():
    standalone = (BACKEND_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines()
    test_lock = (BACKEND_DIR / "requirements-test.lock").read_text(encoding="utf-8")
    builder = (BACKEND_DIR / "scripts" / "build_image_opencv.sh").read_text(encoding="utf-8")

    assert "-r requirements-runtime.txt" in standalone
    release = re.search(r"opencv_python_headless-([0-9.]+)\.tar\.gz", builder)
    assert release
    pin = f"opencv-python-headless=={release[1]}"
    assert pin in standalone
    assert pin in test_lock
    source_hash = re.search(r"([0-9a-f]{64}) +source\.tar\.gz", builder)
    assert source_hash
    assert f"--hash=sha256:{source_hash[1]}" in test_lock


def test_production_lock_overrides_base_setuptools_with_hashed_pin():
    requirements = (BACKEND_DIR / "requirements-runtime.txt").read_text(encoding="utf-8")
    lock = (BACKEND_DIR / "requirements.lock").read_text(encoding="utf-8")
    test_lock = (BACKEND_DIR / "requirements-test.lock").read_text(encoding="utf-8")

    assert "setuptools==84.1.0" in requirements
    for compiled_lock in (lock, test_lock):
        assert "setuptools==84.1.0" in compiled_lock
        assert (
            "sha256:23657205b63d4d31395ab917815247f694aafad28cd21316bf5fd45a51048ea0"
            in compiled_lock
        )
        assert (
            "sha256:5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9"
            in compiled_lock
        )


def test_test_workflow_installs_locks_and_audits_dependencies():
    content = (REPO_ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")

    assert content.count("pip install --require-hashes -r backend/requirements-test.lock") == 2
    assert "python -I -B backend/scripts/audit_runtime.py" in content
    assert content.count("pillow_runtime.py remove") == content.count("pillow_runtime.py verify") == 2
    assert "npm audit --audit-level=high" in content


def test_runtime_excludes_pillow_extension_before_copy_and_verifies_final_install():
    for path in (REPO_ROOT / "Dockerfile", BACKEND_DIR / "Dockerfile.dev"):
        text = path.read_text(encoding="utf-8")
        assert text.index("pillow_runtime.py remove") < text.index("COPY --from=vision /opt/streamflow-venv")
        assert text.rindex("pillow_runtime.py verify") > text.rindex("pip install")
        assert text.index("pillow_runtime.py verify") > text.index("COPY --from=vision /opt/streamflow-venv")


def test_compose_does_not_restore_removed_sidecar_services():
    content = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "redis:" not in content
    assert "redis-server" not in content.lower()
    assert "celery-worker:" not in content


def test_entrypoint_execs_the_api_as_pid_one():
    content = (BACKEND_DIR / "entrypoint.sh").read_text(encoding="utf-8")

    assert "supervisord" not in content
    assert "exec python3 apps/api/web_api.py" in content
    assert "exec setpriv" in content
    assert "gosu" not in content
    assert 'chown -R "$PUID:$PGID" csv logs "$CONFIG_DIR"' in content
    assert 'find "$CONFIG_DIR" -maxdepth 1 -type f -exec chmod 600 {} +' in content


def test_compose_exposes_unraid_compatible_runtime_identity_defaults():
    content = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "PUID=99" in content
    assert "PGID=100" in content


def test_legacy_compose_healthcheck_dependency_is_in_the_runtime_image():
    packages = (BACKEND_DIR / "scripts" / "image_packages.sh").read_text(encoding="utf-8")
    runtime = packages.split("    runtime)", 1)[1].split(";;", 1)[0]
    assert "curl" not in runtime.split()
    build = (BACKEND_DIR / "scripts" / "build_image_ffmpeg.sh").read_text(encoding="utf-8")
    version = re.search(r"^package curl ([0-9.]+)-", build, re.MULTILINE).group(1)
    assert "curl-pkg/usr/bin/curl" in build
    assert f"https://curl.se/download/curl-{version}.tar.xz" in build
    assert f"curl --version | grep -F 'curl {version} '" in build
    assert "curl --version | grep -x 'Protocols: http https'" in build
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert 'test: ["CMD", "python3", "scripts/healthcheck.py"]' in compose


def test_removed_supervisor_config_stays_removed():
    assert not (BACKEND_DIR / "supervisord.conf").exists()


def test_dev_and_production_build_the_same_runtime():
    production = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    development = (BACKEND_DIR / "Dockerfile.dev").read_text(encoding="utf-8")
    runtime = production.split("# Copy backend application code")[0].replace("COPY backend/", "COPY ")
    assert development.startswith(runtime)
    assert 'CMD ["python3", "scripts/healthcheck.py"]' in production


def test_ffmpeg_backport_manifest_is_complete_and_pinned():
    scripts = BACKEND_DIR / "scripts"
    manifest = (scripts / "ffmpeg-backports.txt").read_text(encoding="ascii")
    # The shell reader consumes newline-terminated records in application order.
    assert manifest.endswith("\n")
    rows = manifest.splitlines()
    assert rows
    for row in rows:
        assert re.fullmatch(r"CVE-\d{4}-\d{4,} [a-f0-9]{40} [a-f0-9]{64}", row)
    assert len({row.split()[1] for row in rows}) == len(rows)
    builder = (scripts / "build_image_ffmpeg.sh").read_text(encoding="utf-8")
    assert f'ffmpeg-backports.txt")" -eq {len(rows)}\n' in builder
    assert "sha256sum -c -" in builder
    assert "git apply" in builder


def test_scaler_backports_are_ordered_and_run_upstream_regression_checks():
    scripts = BACKEND_DIR / "scripts"
    records = (scripts / "ffmpeg-backports.txt").read_text(encoding="ascii").splitlines()
    assert [row.split()[1] for row in records if row.startswith("CVE-2026-150646 ")] == [
        "9b549fe43de316f360614e47a0a86f0787812a24",
        "29836ea942678eb9436837bd3222f02605c1e6b8",
        "0a4757173b2fc76c359e7d3ac6bc7096f9e427ea",
    ]
    builder = (scripts / "build_image_ffmpeg.sh").read_text(encoding="utf-8")
    assert "a6e9c950d7ca1bba1d137795ffaf3d63366a5a95.patch" in builder
    test = builder.index("\nlibswscale/tests/swscale -v 16 -scaler_params 1\n")
    assert builder.index("ffmpeg ffprobe libswscale/tests/swscale") < test < builder.index("package ffmpeg ")


def test_media_libraries_have_no_parallel_distribution_copies():
    packages = (BACKEND_DIR / "scripts" / "image_packages.sh").read_text(encoding="utf-8")
    for old in ("libsrt1.5-openssl", "libass9", "libcjson1"):
        assert old not in packages.split()
    production = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY backend/scripts/ffmpeg-backports.txt /tmp/" in production
    assert "sh /tmp/media.sh verify" in production
