# StreamFlow 2.11.0 upgrade notes

These notes cover changes since 2.10.0. Check the [published releases](https://github.com/krinkuto11/streamflow/releases) before pinning an image tag.

## Before updating

1. Back up the entire persistent `/app/data` directory and keep the current image reference and container settings for rollback. Allow active checks to finish before switching images.
2. Verify that `PUID` is a nonzero user ID and that `PGID` matches the group that owns the volume. The Unraid defaults remain 99 and 100. Keep any supplemental GPU groups and device mappings. See the [operations guide](operations-guide.md) for permissions and hardware setup.
3. Keep the existing Dispatcharr administrator connection. Dispatcharr 0.35.0 restricts provider fields on lower-level accounts. StreamFlow needs those fields to select the correct provider login.
4. The bundled healthcheck follows `API_PORT`. Existing Compose files using `curl -f http://localhost:5000/api/health` continue to work on port 5000. The image includes an HTTP/HTTPS build of curl for these checks. If you change the internal port, remove that override or use `test: ["CMD", "python3", "scripts/healthcheck.py"]`.

## After updating

- Check the Dispatcharr connection and channel count. StreamFlow verifies inventory changes before publishing them. An incomplete refresh retains the last valid data for another attempt.
- Allow the automatic database migrations to finish. They add playback start times and a channel lookup index for dead-stream history. Older playback rows can lack a start time. The index migration preserves existing tracker entries.
- Run a Quality Check on a small selection of channels. Under **Changelog**, open the run and expand **Quality check timings**. Review measured and skipped streams, waits by provider and interruptions for viewers. Waits can overlap across streams, so their sum can exceed the duration of the run.
- For sports feeds that show a blank screen before kickoff, open **Settings → Profiles → Edit profile → Stream Checking** and turn off **Remove Dead Streams From Channel** to keep failed feeds. Run another Quality Check once the event starts. A retained feed that passes a fresh check regains its score and rank even with **Allow Automatic Revive** off. Matching a removed feed again still requires that option. Stream limits, viewer protection and the separate removal rule for confirmed silence still apply.
- Expand a channel in **Changelog** to see the recorded order. Exact ties keep their channel order. Reload Dispatcharr before comparing the current assignment with the run. Viewer protection, stream limits and later changes can affect the live list.
- During ordinary playback, verify that a check leaves the active source alone. Provider capacity still comes from M3U accounts and profiles. Dispatcharr's advertised HDHR tuner count only describes the client-facing device.
- Keep your existing video acceleration settings. Visual probes can use hardware decoding. Bitrate measurement copies compressed packets and skips a redundant software retry. A source that yields no reliable bitrate still receives the configured follow-up checks.

## Image security

The container excludes the unused native Pillow ImageMath extension affected by [CVE-2026-137940](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9). Package scanners can still report Pillow 13.0.0. Standalone installations need a [separate mitigation](dependency-management.md#pillow-1300-runtime-mitigation) until a patched release is available.

## New controls and maintenance

Playback history supports sorting by **Last start**. In the shared channel patterns dialog, **Delete Selected** removes only the chosen rules. Review any skipped channels if another edit changed those rules in the meantime.

StreamFlow reads the latest Dispatcharr statistics before submitting measurements so it can retain fields such as the provider's initial buffer. In partial checks, cached streams still participate in ranking and keep their stored measurements. If current statistics cannot be read, it skips the affected write. Dispatcharr still accepts an entire statistics object, so simultaneous changes between the read and write can conflict.

The runtime uses FFmpeg 9.1 with pinned maintenance patches, including [the scaler correction](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/26813). SRT and libass have also been updated. Each platform build runs the scaler regression check before the image is published.
