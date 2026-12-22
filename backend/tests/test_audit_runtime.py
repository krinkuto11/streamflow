"""Only one precise, verified runtime mitigation is permitted by the audit."""

import runpy
from pathlib import Path

import pytest


check = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/audit_runtime.py"))["check_report"]


@pytest.fixture
def report(monkeypatch):
    monkeypatch.setitem(check.__globals__, "find_spec", lambda name: None)
    monkeypatch.setitem(check.__globals__, "version", lambda name: "13.0.0")
    return {"dependencies": [{"name": "pillow", "version": "13.0.0",
                              "vulns": [{"id": "CVE-2026-137940", "fix_versions": []}]}]}


def test_only_verified_mitigation_passes(report, monkeypatch):
    check(report, 1)
    monkeypatch.setitem(check.__globals__, "find_spec", lambda name: object())
    with pytest.raises(RuntimeError):
        check(report, 1)


def test_fix_available_requires_upgrade(report):
    report["dependencies"][0]["vulns"][0]["fix_versions"] = ["13.1.0"]
    with pytest.raises(RuntimeError):
        check(report, 1)


@pytest.mark.parametrize("change", [{"name": "other"}, {"version": "12.0.0"}, {"skip_reason": "offline"}])
def test_unexpected_or_skipped_package_fails(report, change):
    report["dependencies"][0].update(change)
    with pytest.raises(RuntimeError):
        check(report, 1)


def test_second_finding_fails(report):
    report["dependencies"][0]["vulns"].append({"id": "another", "fix_versions": []})
    with pytest.raises(RuntimeError):
        check(report, 1)


def test_unsuccessful_audit_fails_even_without_findings(report):
    report["dependencies"][0]["vulns"] = []
    check(report, 0)
    with pytest.raises(RuntimeError):
        check(report, 1)
    with pytest.raises(RuntimeError):
        check({"dependencies": []}, 0)
