"""Resolve image names once and promote only this run's two native digests."""
import datetime
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote


_STABLE = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)')
_VERSION = re.compile(_STABLE.pattern + r'(?:-[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)?')


def image_metadata(ref, event, requested, date):
    # A GitHub release created by release.yml's GITHUB_TOKEN does not fire
    # another workflow. Publish the exact same version on a semantic tag push.
    tag = ref.removeprefix('refs/tags/').removeprefix('v') if ref.startswith('refs/tags/') else ''
    if requested and (event != 'workflow_dispatch' or ref != 'refs/heads/main'):
        raise ValueError('Version overrides require a manual build of main')
    if requested or event == 'release' or _VERSION.fullmatch(tag):
        version = requested or tag
        if not _VERSION.fullmatch(version) or len(version) > 128:
            raise ValueError('Expected a semantic version such as 2.10.0')
        return version, version, True

    name = re.sub(r'[^A-Za-z0-9-]+', '-', ref.split('/')[-1]).strip('-')
    if not name or len(name) > 128:
        raise ValueError('Invalid image tag')
    if ref == 'refs/heads/main':
        primary = 'latest'
    elif ref == 'refs/heads/dev':
        primary = 'dev'
    else:
        primary = name
        if primary.isdecimal() or primary.lower() in {'dev', 'main', 'latest'}:
            raise ValueError('Reserved image tag')
    return primary, f'{name}-{date}', False


def published_versions(owner, owner_type):
    """Include manual versions as well as versions from tags, across every page."""
    if not owner_type:
        owner_type = subprocess.check_output(['gh', 'api', f'users/{owner}', '--jq', '.type'], text=True).strip()
    namespace = {'Organization': 'orgs', 'User': 'users'}[owner_type]
    path = f'{namespace}/{owner}/packages/container/streamflow/versions?per_page=100'
    tags = subprocess.check_output(
        ['gh', 'api', '--paginate', path, '--jq', '.[].metadata.container.tags[]'], text=True,
    ).splitlines()
    return {tag.removeprefix('v') for tag in tags if _STABLE.fullmatch(tag.removeprefix('v'))}


def release_aliases(primary, published, *, allow_latest):
    if not _STABLE.fullmatch(primary):
        return []
    candidate = tuple(map(int, primary.split('.')))
    newer = [tuple(map(int, tag.split('.'))) for tag in published if _STABLE.fullmatch(tag)]
    newer = [version for version in newer if version > candidate]
    aliases = []
    # A maintenance release can advance its own minor or major alias without
    # replacing a newer version in another release family.
    for width in (2, 1):
        if not any(other[:width] == candidate[:width] for other in newer):
            aliases.append('.'.join(primary.split('.')[:width]))
    if allow_latest and not newer:
        aliases.append('latest')
    return aliases


def manifest_args(primary, release, directory, repository, *, published=(), allow_latest=True):
    tags = [primary]
    if release:
        tags.extend(release_aliases(primary, published, allow_latest=allow_latest))
    digests = sorted(p.name for p in directory.iterdir() if p.is_file())
    if len(digests) != 2 or any(not re.fullmatch('[0-9a-f]{64}', d) for d in digests):
        raise ValueError('Expected two distinct image digests')
    args = ['docker', 'buildx', 'imagetools', 'create']
    for tag in tags:
        args.extend(('-t', f'{repository}:{tag}'))
    return args + [f'{repository}@sha256:{d}' for d in digests]


def require_current_ref(ref, commit, repo):
    # The commits endpoint resolves annotated tags to their underlying commit.
    if not ref.startswith(('refs/heads/', 'refs/tags/')):
        raise ValueError('Expected a branch or tag')
    if ref.startswith('refs/heads/'):
        target = quote(ref.removeprefix('refs/'), safe='/')
        path, field = f'repos/{repo}/git/ref/{target}', '.object.sha'
    else:
        target = quote(ref.removeprefix('refs/'), safe='')
        path, field = f'repos/{repo}/commits/{target}', '.sha'
    head = subprocess.check_output(
        ['gh', 'api', path, '--jq', field], text=True,
    ).strip()
    if head != commit:
        raise RuntimeError('Branch or tag has moved, refusing to publish this build')


def on_main(commit, repo):
    status = subprocess.check_output(
        ['gh', 'api', f'repos/{repo}/compare/{commit}...main', '--jq', '.status'], text=True,
    ).strip()
    return status in {'identical', 'ahead'}


def publish(env, directory):
    primary = env['IMAGE_TAG']
    release = env['RELEASE'] == '1'
    repo = env['GITHUB_REPOSITORY']
    commit = env['GITHUB_SHA']
    stable = release and _STABLE.fullmatch(primary)
    published = published_versions(env['GITHUB_REPOSITORY_OWNER'], env['OWNER_TYPE']) if stable else ()
    args = manifest_args(
        primary, release, directory, env['IMAGE'], published=published,
        allow_latest=bool(stable and on_main(commit, repo)),
    )
    # Re-check the producer immediately before publication, inside the tag lock.
    require_current_ref(env['GITHUB_REF'], commit, repo)
    subprocess.run(args, check=True)


def main():
    env = os.environ
    if sys.argv[1] == 'metadata':
        primary, version, release = image_metadata(
            env['GITHUB_REF'], env['GITHUB_EVENT_NAME'], env.get('REQUESTED_VERSION', ''),
            datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d'),
        )
        with open(env['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            print(f'tag={primary}\nversion={version}\nrelease={int(release)}', file=output)
    elif sys.argv[1] == 'publish':
        publish(env, Path('/tmp/digests'))
    else:
        raise ValueError('Unknown build operation')


if __name__ == '__main__':
    main()
