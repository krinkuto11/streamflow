"""Audit every locked dependency. Retire this mitigation with Pillow 13.1.0."""

import json
import subprocess
import sys
from importlib.metadata import version
from importlib.util import find_spec


def check_report(report, returncode):
    dependencies = report["dependencies"]
    if not dependencies or any("skip_reason" in dep for dep in dependencies):
        raise RuntimeError("Incomplete pip-audit report")
    findings = [(dep["name"], dep["version"], issue)
                for dep in dependencies for issue in dep["vulns"]]
    if returncode != int(bool(findings)):
        raise RuntimeError(f"Unexpected pip-audit exit code {returncode}")
    for name, release, issue in findings:
        print(name, release, issue["id"], "fix versions", issue["fix_versions"])
    for name, release, issue in findings:
        # The vulnerable native code must be absent in both CI and the final
        # image. A published fix, any other version or any other finding fails.
        if (name != "pillow" or release != "13.0.0" or issue["id"] != "CVE-2026-137940"
                or issue["fix_versions"] != [] or version("Pillow") != release
                or find_spec("PIL._imagingmath") is not None):
            raise RuntimeError(f"Unresolved vulnerability in {name} {release}: {issue['id']}")
        print("CVE-2026-137940 mitigated by excluding PIL._imagingmath from the runtime")


if __name__ == "__main__":
    result = subprocess.run(
        [sys.executable, "-m", "pip_audit", "-r", "backend/requirements.lock",
         "--require-hashes", "--disable-pip", "--format=json"],
        stdout=subprocess.PIPE, check=False,
    )
    check_report(json.loads(result.stdout), result.returncode)
