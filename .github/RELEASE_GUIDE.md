# Release Guide

## Publish a version

Choose **one** of these paths after the release commit has passed review.

- On GitHub, open **Releases → Draft a new release**, choose the release commit
  on `main`, enter a version tag and notes, then publish the release.
- To use Git, tag the release commit and push that tag. The release workflow
  reads the matching section in `CHANGELOG.md`, preserves existing releases,
  and creates any missing release using the built-in GitHub token.

```bash
git tag -a v2.10.0 -m "Release version 2.10.0"
git push origin v2.10.0
```

The version tag push and a published release both use the same image naming
rules. The push can publish the image independently because [events created
by the workflow token](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)
normally do not trigger another workflow.

### Image tags

Use numeric [semantic versions](https://semver.org/) such as `2.10.0`.
An optional leading `v` on a Git tag is removed from the image version.
Use a suffix such as `-rc.1` for every prerelease, including when using the
GitHub release form. A prerelease gets only its full version tag.

| Source | Image tags |
| --- | --- |
| Push or manual build of `dev` | `dev` |
| Manual candidate branch, such as `codex/fix-one` | `fix-one` |
| Manual `main` build with an empty version | `latest` |
| Stable version `v2.10.0` | `2.10.0` plus eligible aliases `2.10`, `2` and `latest` |
| Prerelease `v2.10.0-rc.1` | `2.10.0-rc.1` |

Only a manual build of `main` can supply a version override. Leave this
field empty for candidate branches and tagged builds. Branch names whose
final component would claim a reserved tag or a numeric major are rejected.

Stable releases compare the numeric version against the [published container
versions](https://docs.github.com/en/rest/packages/packages) inside the publication
lock. A newer patch protects all three aliases. A newer minor in the same major
protects the major and `latest`. A newer major protects `latest`. For example,
after `2.11.0`, publishing `2.10.1` can still advance `2.10`. A release must also
be on the history of `main` to advance `latest`.

### Development and publication checks

Pull requests run the stable, integration, frontend, and CodeQL jobs. Pushes to
`dev` run the same workflows inside the image workflow. A failed job prevents
publication. The final job checks the branch or tag against the tested commit
inside the publication lock and joins the two digests produced by that run.
Releases and manual `main` builds share a lock. Development and candidate
tags have separate locks.

Each architecture has a BuildKit SBOM and a 30-day package report artifact.
Match `identity.json` with the commit and digest before reviewing `packages.json`.
A missing or invalid report blocks publication. Reports include base-image
packages, so findings are initially for review. Review new fixable findings
before promoting a release and document dispositions for accepted exceptions.

See [Docker attestations](https://docs.docker.com/build/ci/github-actions/attestations/)
and [GitHub reusable workflows](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows).

## Troubleshooting

If a release does not trigger a workflow, verify the release is published, the
tag follows the version format, and Actions is enabled. If publication fails,
check the workflow token's package permissions and verify that the source
branch or Git tag still points to the tested commit. Resolve any failed package
lookup before retrying.
