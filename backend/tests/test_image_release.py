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
    ("tags/v2.10.0", "push", "", ("2.10.0", "2.10.0", True)),
    ("tags/2.10.0", "push", "", ("2.10.0", "2.10.0", True)),
    ("tags/v2.10.1-rc.2", "push", "", ("2.10.1-rc.2", "2.10.1-rc.2", True)),
    ("tags/v2.10.1-rc.2", "release", "", ("2.10.1-rc.2", "2.10.1-rc.2", True)),
    ("tags/v2.10.1", "workflow_dispatch", "", ("2.10.1", "2.10.1", True)),
    ("heads/main", "workflow_dispatch", "2.10.0", ("2.10.0", "2.10.0", True)),
])
def test_image_identity(ref, event, manual, expected):
    assert release["image_metadata"]("refs/" + ref, event, manual, "20260101") == expected


@pytest.mark.parametrize("ref,version", [
    ("heads/test/dev", ""), ("tags/latest", ""), ("heads/main", "dev"),
    ("heads/test/2", ""), ("tags/2", ""), ("heads/dev", "2.10.0"),
    ("heads/codex/demo", "2.10.0"), ("tags/v2.10.1", "2.10.2"),
    ("heads/main", "2.10.0-rc..2"), ("heads/main", "2.10.0-" + "a" * 123),
])
def test_reject_ambiguous_names(ref, version):
    with pytest.raises(ValueError):
        release["image_metadata"]("refs/" + ref, "workflow_dispatch", version, "20260101")


@pytest.mark.parametrize("known,expected", [
    (["2.9.9"], ["2.10", "2", "latest"]),
    (["2.10.0"], ["2.10", "2", "latest"]),
    (["2.11.0-rc1"], ["2.10", "2", "latest"]),
    (["3.0.0"], ["2.10", "2"]),
    (["3.0.0", "2.11.0"], ["2.10"]),
    (["2.10.1"], []),
])
def test_maintenance_release_cannot_roll_back_newer_aliases(known, expected):
    aliases = release["release_aliases"]
    assert aliases("2.10.0", known, allow_latest=True) == expected
    assert aliases("2.10.0-rc.2", known, allow_latest=True) == []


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


def _publish_environment(tmp_path, ref, tag, stable=False):
    for digit in "ab":
        (tmp_path / (digit * 64)).touch()
    return {
        "GITHUB_REF": "refs/" + ref, "GITHUB_SHA": "head", "GITHUB_REPOSITORY": "owner/project",
        "GITHUB_REPOSITORY_OWNER": "owner", "OWNER_TYPE": "User", "IMAGE": "registry/image",
        "IMAGE_TAG": tag, "RELEASE": "1" if stable else "0",
    }


@pytest.mark.parametrize("ref,tag", [("heads/dev", "dev"), ("heads/codex/fix-one", "fix-one")])
def test_branch_builds_need_only_their_current_head(tmp_path, ref, tag):
    env = _publish_environment(tmp_path, ref, tag)
    with patch.object(subprocess, "check_output", return_value="head\n") as query, \
            patch.object(subprocess, "run") as docker:
        release["publish"](env, tmp_path)
    query.assert_called_once()
    assert query.call_args.args[0][2] == f"repos/owner/project/git/ref/{ref}"
    assert docker.call_args.args[0][4:-2] == ["-t", f"registry/image:{tag}"]


@pytest.mark.parametrize("status,latest", [("identical", True), ("ahead", True), ("behind", False), ("diverged", False)])
def test_release_requires_main_ancestry_for_latest_and_current_tag(tmp_path, status, latest):
    env = _publish_environment(tmp_path, "tags/v2.10.0", "2.10.0", stable=True)
    with patch.object(subprocess, "check_output", side_effect=["2.9.9\n", status, "head"]) as query, \
            patch.object(subprocess, "run") as docker:
        release["publish"](env, tmp_path)
    assert "--paginate" in query.call_args_list[0].args[0]
    assert "users/owner/packages/container/streamflow/versions?per_page=100" in query.call_args_list[0].args[0]
    assert "repos/owner/project/commits/tags%2Fv2.10.0" in query.call_args.args[0]
    assert ("registry/image:latest" in docker.call_args.args[0]) is latest


def test_stale_tag_or_missing_publication_state_cannot_move_any_alias(tmp_path):
    env = _publish_environment(tmp_path, "tags/v2.10.0", "2.10.0", stable=True)
    for responses in (["2.9.9", "ahead", "new"], [OSError("lookup failed")]):
        with patch.object(subprocess, "check_output", side_effect=responses), \
                patch.object(subprocess, "run") as docker, pytest.raises((RuntimeError, OSError)):
            release["publish"](env, tmp_path)
        docker.assert_not_called()


def test_older_manual_version_cannot_replace_published_patch(tmp_path):
    env = _publish_environment(tmp_path, "heads/main", "2.10.0", stable=True)
    env["OWNER_TYPE"] = "Organization"
    with patch.object(subprocess, "check_output", side_effect=["2.9.9\n2.10.1\ndev", "identical", "head"]) as query, \
            patch.object(subprocess, "run") as docker:
        release["publish"](env, tmp_path)
    assert "orgs/owner/packages/container/streamflow/versions?per_page=100" in query.call_args_list[0].args[0]
    assert docker.call_args.args[0][4:-2] == ["-t", "registry/image:2.10.0"]


def test_release_job_requires_both_suites_and_both_builds():
    ci = (WORKFLOWS / "ci.yml").read_text()
    assert "needs: [metadata, tests, analysis, build]" in ci.split("  merge:", 1)[1]
    assert "sbom: true" in ci
    assert "needs.metadata.outputs.release == '1' || needs.metadata.outputs.tag == 'latest'" in ci
    assert "queue: max" in ci
    assert "tags:" in ci and "types: [published]" in ci
    notes = (WORKFLOWS / "release.yml").read_text()
    assert "--verify-tag" in notes and "--prerelease" in notes
    for workflow in WORKFLOWS.glob("*.yml"):
        for ref in re.findall(r"uses:\s*([^\s]+)", workflow.read_text()):
            assert ref.startswith("./") or re.search(r"@[a-f0-9]{40}$", ref)
