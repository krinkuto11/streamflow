"""Contract tests for publishing the exact pair of tested native images."""
from pathlib import Path
import re
import runpy
import subprocess
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
release = runpy.run_path(str(ROOT / "scripts" / "image_release.py"))


@pytest.mark.parametrize("ref,event,manual,expected", [
    ("heads/dev", "push", "", ("dev", "dev-20260101", False)),
    ("heads/main", "workflow_dispatch", "", ("latest", "main-20260101", False)),
    ("heads/codex/fix-one", "workflow_dispatch", "", ("fix-one", "fix-one-20260101", False)),
    ("tags/v2.10.0", "release", "", ("2.10.0", "2.10.0", True)),
    ("heads/main", "workflow_dispatch", "2.10.0", ("2.10.0", "2.10.0", True)),
])
def test_image_identity(ref, event, manual, expected):
    assert release["image_metadata"]("refs/" + ref, event, manual, "20260101") == expected


def test_reject_ambiguous_names():
    for ref, version in (("refs/heads/test/dev", ""), ("refs/tags/latest", ""), ("refs/heads/main", "dev")):
        with pytest.raises(ValueError):
            release["image_metadata"](ref, "workflow_dispatch", version, "20260101")


def test_stale_branch_is_rejected_and_lookup_failures_propagate():
    verify = release["require_current_ref"]
    with patch.object(subprocess, "check_output", return_value="new\n"):
        with pytest.raises(RuntimeError, match="moved"):
            verify("refs/heads/dev", "old", "owner/project")
        verify("refs/heads/dev", "new", "owner/project")
    with patch.object(subprocess, "check_output", side_effect=OSError):
        with pytest.raises(OSError):
            verify("refs/heads/dev", "new", "owner/project")


def test_only_the_two_native_digests_are_promoted(tmp_path):
    build = release["manifest_args"]
    (tmp_path / ("a" * 64)).touch()
    with pytest.raises(ValueError):
        build("dev", False, tmp_path, "image")
    (tmp_path / ("b" * 64)).touch()
    args = build("dev", False, tmp_path, "image")
    assert args[4:6] == ["-t", "image:dev"]
    assert args[6:] == ["image@sha256:" + digit * 64 for digit in "ab"]
    assert "image:latest" in build("2.10.0", True, tmp_path, "image")
    assert "image:latest" not in build("2.10.0-rc1", True, tmp_path, "image")
    (tmp_path / "extra").touch()
    with pytest.raises(ValueError):
        build("dev", False, tmp_path, "image")


def test_release_job_requires_both_suites_and_both_builds():
    ci = (WORKFLOWS / "ci.yml").read_text()
    assert "needs: [metadata, tests, analysis, build]" in ci.split("  merge:", 1)[1]
    assert "sbom: true" in ci
    for workflow in WORKFLOWS.glob("*.yml"):
        for ref in re.findall(r"uses:\s*([^\s]+)", workflow.read_text()):
            assert ref.startswith("./") or re.search(r"@[a-f0-9]{40}$", ref)
