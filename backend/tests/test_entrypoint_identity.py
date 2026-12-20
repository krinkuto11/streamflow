"""Exercise the image's Bash entrypoint without changing host accounts or files."""

import shutil
import sys
from pathlib import Path
import subprocess

import pytest


BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not BASH, reason="The container entrypoint requires Linux Bash"
)


@pytest.fixture
def start(tmp_path):
    source = Path(__file__).resolve().parents[1] / "entrypoint.sh"
    script = tmp_path / "entrypoint.sh"
    script.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    # Only these stand-ins are on PATH, even when pytest itself runs as root.
    stub = tmp_path / "stub"
    stub.write_text(
        """#!/bin/bash
case "${0##*/}" in
    id)
        if [ "$1" = -G ]; then echo "${TEST_GROUPS:-0}"; else echo "${TEST_UID:-0}"; fi ;;
    date|getent|cut) : ;;
    *)
        printf '%s' "${0##*/}" >> calls
        printf '\\t%s' "$@" >> calls
        printf '\\n' >> calls
        if [ "${0##*/}" = setpriv ]; then exit "${DROP_EXIT:-0}"; fi ;;
esac
""",
        encoding="utf-8",
    )
    stub.chmod(0o700)
    for cmd in "date id getent cut groupadd usermod mkdir chown chmod find setpriv python3".split():
        (tmp_path / cmd).symlink_to(stub)

    def invoke(**environment):
        result = subprocess.run(
            [BASH, "./entrypoint.sh", "two words", "--option"],
            cwd=tmp_path,
            env={"PATH": str(tmp_path), "CONFIG_DIR": "data dir", **environment},
            capture_output=True,
            text=True,
            timeout=10,
        )
        log = tmp_path / "calls"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return result, [line.split("\t") for line in lines]

    return invoke


def test_default_user_and_file_permissions_precede_privilege_drop(start):
    result, calls = start()
    assert result.returncode == 0, result.stderr
    assert ["chown", "-R", "99:100", "csv", "logs", "data dir"] in calls
    assert ["chmod", "700", "csv", "logs", "data dir"] in calls
    assert calls[-1] == [
        "setpriv", "--reuid", "99", "--regid", "100", "--clear-groups",
        "--inh-caps=-all", "--no-new-privs", "--", "./entrypoint.sh", "two words", "--option",
    ]
    assert not any(cmd[0] == "python3" for cmd in calls)


def test_docker_device_groups_survive_without_root_or_primary_group(start):
    result, calls = start(PUID="0099", PGID="0123", TEST_GROUPS="0 123 109 44")
    assert result.returncode == 0, result.stderr
    assert calls[-1][:7] == ["setpriv", "--reuid", "99", "--regid", "123", "--groups", "109,44"]


@pytest.mark.parametrize("env", [
    {"PUID": "0"}, {"PUID": "000"}, {"PUID": "1:2"}, {"PGID": "3:4"},
    {"PUID": "4294967295"}, {"PGID": "4294967296"}, {"PUID": "-1"},
])
def test_invalid_identity_is_rejected_before_changing_ownership(start, env):
    result, calls = start(**env)
    assert result.returncode == 1
    assert "PUID" in result.stderr
    assert calls == []


def test_failed_privilege_drop_does_not_run_the_server_as_root(start):
    result, calls = start(DROP_EXIT="127")
    assert result.returncode == 127
    assert calls[-1][0] == "setpriv"
    assert not any(cmd[0] == "python3" for cmd in calls)


@pytest.mark.parametrize("env", [
    {"TEST_UID": "1001"},
    {"PUID": "0", "STREAMFLOW_RUN_AS_ROOT": "true"},
])
def test_explicit_root_or_existing_nonroot_context_skips_account_setup(start, env):
    result, calls = start(**env)
    assert result.returncode == 0, result.stderr
    assert [cmd[0] for cmd in calls] == ["mkdir", "python3", "python3"]
    assert calls[-1][1] == "apps/api/web_api.py"
