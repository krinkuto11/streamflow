# Release Guide

## Creating a Release

To publish a new version to GitHub Container Registry (GHCR), you need to create a GitHub release:

### Steps

1. **Create a Git Tag** (locally or via GitHub UI)
   ```bash
   git tag -a v1.0.0 -m "Release version 1.0.0"
   git push origin v1.0.0
   ```

2. **Create a GitHub Release**
   - Go to the repository on GitHub
   - Navigate to "Releases" â†’ "Create a new release"
   - Select or create a new tag (e.g., `v1.0.0`)
   - Fill in the release title and description
   - Click "Publish release"

3. **Automated Build and Push**
   - Once the release is published, GitHub Actions will automatically:
     - Build the frontend
     - Build Docker images for both architectures using native runners:
       - linux/amd64 on ubuntu-latest
       - linux/arm64 on ubuntu-22.04-arm
     - Combine into multi-arch manifest and push to GHCR with multiple tags:
       - `ghcr.io/krinkuto11/streamflow:latest`
       - `ghcr.io/krinkuto11/streamflow:1.0.0`
       - `ghcr.io/krinkuto11/streamflow:1.0`
       - `ghcr.io/krinkuto11/streamflow:1`

### Versioning

Use [Semantic Versioning](https://semver.org/):
- **Major version** (v1.0.0 â†’ v2.0.0): Breaking changes
- **Minor version** (v1.0.0 â†’ v1.1.0): New features, backwards compatible
- **Patch version** (v1.0.0 â†’ v1.0.1): Bug fixes, backwards compatible

### Development and publication checks

Pull requests run the stable, integration, frontend, and CodeQL jobs. Pushes to
`dev` run the same workflows inside the image workflow. A failed job prevents
publication. The final job checks the branch head again while holding the tag
lock. It joins the two digests produced by that run and updates `dev`.

Each architecture has a BuildKit SBOM and a 30-day package report artifact.
Match `identity.json` with the commit and digest before reviewing `packages.json`.
A missing or invalid report blocks publication. Reports include base-image
packages, so findings are initially for review. Review new fixable findings
before promoting a release and document dispositions for accepted exceptions.
Stable releases publish the numeric version, major.minor, major and latest.
Prereleases only publish the full prerelease version. Development tags cannot
be selected via a version override.

See [Docker attestations](https://docs.docker.com/build/ci/github-actions/attestations/)
and [GitHub reusable workflows](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows).

## Troubleshooting

### Release doesn't trigger workflow
- Ensure the release is set to "Published" (not draft)
- Check that the tag follows semantic versioning (e.g., v1.0.0)
- Verify GitHub Actions is enabled for the repository

### Docker push fails
- Ensure GITHUB_TOKEN has write permissions to packages
- Check that the repository name matches the workflow configuration
