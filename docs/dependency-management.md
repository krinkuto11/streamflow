# Dependency Management

## Dependabot policy

The active configuration is [`.github/dependabot.yml`](../.github/dependabot.yml)
on the default branch, `main`. Keep the same configuration on `dev` so future
releases preserve this policy.

| Updates | Target | Policy |
| --- | --- | --- |
| Frontend npm versions | `dev` | Check weekly on Monday at 10:00 Europe/Berlin; group runtime and development minor/patch updates separately; review major updates individually, except the coupled React family. |
| GitHub Actions versions | `dev` | Same weekly schedule; group minor/patch updates and review major updates individually. |
| Frontend / GitHub Actions security fixes | `main` | Dependabot security updates use the default branch; group minor/patch fixes separately by ecosystem and leave major fixes individual. |

Version PRs are limited to five for npm and three for GitHub Actions. Newly
published versions have a three-day cooldown; npm major versions have a seven-day
cooldown. Security updates have no version-update cooldown. Their configuration
entries omit `target-branch` and set `open-pull-requests-limit: 0` to suppress
regular version PRs against `main`; the zero limit does not disable security PRs.
The schedule in those entries is required configuration, not a delay on alerts
or security fixes.

There is no automatic merge. Dependency PRs must pass the existing Tests and
CodeQL workflows and receive compatibility review. After merging a security fix
into `main`, carry the relevant manifest/lockfile or workflow change into `dev`
so the next release retains the fix. Regular updates reach `main` through the
normal release process.

React, React DOM, `@types/react`, and `@types/react-dom` share a dedicated group
for all version updates. Their major versions must remain compatible: upgrading
React DOM or its types alone can make `npm ci` fail before tests run. Regenerate
the lockfile together and validate the complete frontend and its live UI;
never bypass peer conflicts with `--force` or `--legacy-peer-deps`.

Repository administrators must keep Dependabot alerts and security updates
enabled in **Settings -> Advanced Security -> Dependabot**; the YAML config
does not enable those repository switches. See GitHub's
[configuration reference](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference)
and [security update guidance](https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/secure-your-dependencies/configure-security-updates).

## Python locks and media images

For older Compose healthchecks, the media stage also packages the
[curl CLI](https://curl.se/download.html) with HTTP and HTTPS support.
It links libcurl statically and uses the system OpenSSL and zlib. Review
[curl advisories](https://curl.se/docs/security.html) when updating the image.
Update the pinned tarball, SHA-256, runtime version check and package version
together in `backend/scripts/build_image_ffmpeg.sh`. Verify the legacy
`curl -f http://localhost:5000/api/health` check alongside the bundled check.

Python updates remain coordinated, reviewed lockfile updates. Dependabot's
current pip fetcher discovers `.txt` and `.in` requirements, and its pip-compile
integration pairs `.in` inputs with `.txt` outputs. StreamFlow instead has
human-edited `.txt` inputs and custom `.lock` outputs. Enabling a plain `pip`
entry would not maintain the production and test locks installed by Docker and
CI. Keep both locks in sync using the procedure below; CI continues to audit the
production lock with `pip-audit`. Sources: Dependabot's
[pip file discovery](https://github.com/dependabot/dependabot-core/blob/main/python/lib/dependabot/python/shared_file_fetcher.rb)
and [pip-compile lock matching](https://github.com/dependabot/dependabot-core/blob/main/python/lib/dependabot/python/pip_compile_file_matcher.rb).

Docker base images and FFmpeg/ffprobe pins also remain manually reviewed because
the media toolchain must retain its tested compatibility with Dispatcharr.

The Dockerfiles use the same pinned Ubuntu 26.04 base. Keep the deadsnakes
signing key checksum and the Python 3.11 package restriction in sync. The
[FFmpeg build script](../backend/scripts/build_image_ffmpeg.sh) pins source
archives for FFmpeg, NVIDIA codec headers, SRT, libass, cJSON and librist. Verify
release signatures with the [FFmpeg release key](https://ffmpeg.org/download.html).
For a maintenance snapshot, review the [changes since the signed release](https://github.com/FFmpeg/FFmpeg/compare/n9.1...7b146437302f8fa39c94e26a088cc1b9ca0483fc)
and record the full upstream commit and archive SHA-256. The
[backport list](../backend/scripts/ffmpeg-backports.txt) records the CVE,
upstream commit and SHA-256 of each additional patch in application order.
Drop incorporated patches on upgrade, verify the remaining patches against
upstream and update the count in the script. The image includes this list
and the source URL under `/usr/share/doc/streamflow-ffmpeg/`.

The three scaler fixes from [FFmpeg #26813](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/26813)
share a CVE and must stay in order. The media stage also runs the
[upstream regression suite](https://github.com/FFmpeg/FFmpeg/commit/a6e9c950d7ca1bba1d137795ffaf3d63366a5a95)
directly with `libswscale/tests/swscale -v 16 -scaler_params 1`. Its source
checksum covers the adjustments for the older 9.1 test runner. Once FFmpeg
includes the fixes and test, switch to its native `fate-sws-scaler-params`
target and remove the test backport.

The local FFmpeg, SRT, libass, cJSON and librist packages retain the source names
in the image inventory. Distribution advisories may still match the source
name after an upstream fix. Review the installed versions and backports
alongside the raw report. SRT uses system OpenSSL and RIST uses system
GnuTLS and Nettle. RIST also loads the cJSON core library built with the
[Debian patch series](https://tracker.debian.org/pkg/cjson). When updating,
check both source hashes against the Debian source control file. Both
Dockerfiles check the loaded libraries in the runtime stage. Build tools
stay in the builder stages.

For each platform, check the package report and the published SPDX inventory.
Compare the same transport streams in StreamFlow and Dispatcharr for frame
counts, decoded video, track presence, silence, black frames and frozen
frames. On a GPU host, compare hardware and software decoding of the same
clip. Build-time hardware backend detection only establishes compiled support.

## Regenerating Python locks

StreamFlow keeps human-edited Python inputs separate from generated install locks.

- `backend/requirements-bootstrap.lock` pins the pip wheel installed in the image virtual environment. Update its version and wheel hash together from PyPI.
- `backend/requirements-runtime.txt` lists the Python packages shared by the image and standalone installs.
- `backend/requirements.txt` includes the shared packages and pins the OpenCV wheel for standalone installs and CI.
- `backend/requirements-dev.txt` lists test and audit tooling.
- `backend/requirements.lock` is the hashed Python 3.11 production lock used by the image.
- `backend/requirements-test.lock` is the hashed Python 3.11 CI/test lock.

The production image builds the Python OpenCV extension from the matching
source archive with [build_image_opencv.sh](../backend/scripts/build_image_opencv.sh).
It disables OpenCV video I/O to avoid shipping a second copy of FFmpeg. When
upgrading OpenCV, update the standalone pin, the archive URL, its SHA-256
checksum and the expected OpenCV version in the script together. Review the
[PyPI release files](https://pypi.org/project/opencv-python-headless/#files)
and verify the image on amd64 and arm64. The build checks logo matching,
image formats and the absence of video capture.

Regenerate both locks with Python 3.11 and `pip-tools 7.5.3`.

```bash
python -m pip install pip-tools==7.5.3
python -m piptools compile backend/requirements-runtime.txt \
  --output-file backend/requirements.lock --generate-hashes --strip-extras \
  --resolver backtracking --newline lf --no-emit-index-url --no-emit-trusted-host \
  --allow-unsafe --upgrade
python -m piptools compile backend/requirements.txt backend/requirements-dev.txt \
  --output-file backend/requirements-test.lock --generate-hashes --strip-extras \
  --resolver backtracking --newline lf --no-emit-index-url --no-emit-trusted-host \
  --allow-unsafe --upgrade
```

`--allow-unsafe` is intentional: the production input pins `setuptools` so the
container replaces vulnerable vendored build tooling inherited from the Python
base image, and both lock files must retain that reviewed version and its hashes.

### Pillow 13.0.0 runtime mitigation

[Pillow's advisory](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9)
covers integer arithmetic in the optional native ImageMath extension. StreamFlow uses
image decoding and frame hashes. Production and development images omit the affected
extension from the copied virtual environment. Both images and both backend test jobs
verify that it is absent and exercise JPEG, PNG and all four frame hashes.

The lock and package metadata still identify Pillow 13.0.0. Version scanners may
report CVE-2026-137940. The CI audit keeps that finding visible and accepts it only
for this version with the component absent and no fix version in the audit report.
Any other finding or a published fix reported by the audit fails the build.

When [Pillow 13.1.0](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9)
or a patched release is available, update both locks, retire this build step and
the temporary audit handling, and rerun the image and frame tests.

A regular pip installation retains the extension. To match the image, start with a
fresh virtual environment dedicated to StreamFlow. After installing Pillow 13.0.0,
run the removal step once and verify it after any dependency changes. From the
repository root, verify a regenerated test lock with these commands.

```bash
python -m pip install --require-hashes -r backend/requirements-test.lock
python -I -B backend/scripts/pillow_runtime.py remove
python -I -B backend/scripts/pillow_runtime.py verify
python -I -B backend/scripts/audit_runtime.py
python -m pytest backend/tests -m "not integration and not live" -q
python -m pytest backend/tests -m "integration and not live" -q
```

Frontend installs use `npm ci` and `frontend/package-lock.json`. Run `npm audit
--audit-level=high`, the complete frontend test suite, and the production build
after dependency updates.
