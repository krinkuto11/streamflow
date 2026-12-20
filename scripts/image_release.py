"""Resolve image names once and promote only this run's two native digests."""
import datetime
import os
from pathlib import Path
import re
import subprocess
import sys


def image_metadata(ref, event, requested, date):
    tag = ref.removeprefix('refs/tags/')
    release = event == 'release' or bool(requested)
    if release:
        version = requested or tag.removeprefix('v')
        if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?', version):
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
        if primary.lower() in {'dev', 'main', 'latest'}:
            raise ValueError('Reserved image tag')
    return primary, f'{name}-{date}', False


def manifest_args(primary, release, directory, repository):
    tags = [primary]
    if release and '-' not in primary:
        major, minor, _ = primary.split('.')
        tags += [f'{major}.{minor}', major, 'latest']
    digests = sorted(p.name for p in directory.iterdir() if p.is_file())
    if len(digests) != 2 or any(not re.fullmatch('[0-9a-f]{64}', d) for d in digests):
        raise ValueError('Expected two distinct image digests')
    args = ['docker', 'buildx', 'imagetools', 'create']
    for tag in tags:
        args.extend(('-t', f'{repository}:{tag}'))
    return args + [f'{repository}@sha256:{d}' for d in digests]


def require_current_ref(ref, commit, repo):
    # This runs inside the publication lock after tests, scans and downloads.
    if ref.startswith('refs/heads/'):
        head = subprocess.check_output(
            ['gh', 'api', f'repos/{repo}/git/ref/{ref.removeprefix("refs/")}', '--jq', '.object.sha'],
            text=True,
        ).strip()
        if head != commit:
            raise RuntimeError('Branch has moved, refusing to publish this build')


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
        args = manifest_args(env['IMAGE_TAG'], env['RELEASE'] == '1', Path('/tmp/digests'), env['IMAGE'])
        require_current_ref(env['GITHUB_REF'], env['GITHUB_SHA'], env['GITHUB_REPOSITORY'])
        subprocess.run(args, check=True)
    else:
        raise ValueError('Unknown build operation')


if __name__ == '__main__':
    main()
