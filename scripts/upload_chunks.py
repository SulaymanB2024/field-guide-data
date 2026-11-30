#!/usr/bin/env python3
"""Upload large research snapshots through normal authenticated gh, one bounded part at a time."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from network_guard import request, command_environment


def gh(*args):
    with request('github-transfer'):
        result = subprocess.run(['gh', *args], text=True, capture_output=True, timeout=180, env=command_environment())
        if result.returncode:
            raise RuntimeError(result.stderr.strip()[-1400:])
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', required=True)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--release-id', required=True, type=int)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--scratch', required=True, type=Path)
    parser.add_argument('--chunk-mib', type=int, default=32)
    parser.add_argument('files', type=Path, nargs='+')
    args = parser.parse_args()
    if not 8 <= args.chunk_mib <= 32:
        parser.error('--chunk-mib must be between 8 and 32')
    release = json.loads(gh('api', f'repos/{args.repo}/releases/{args.release_id}'))
    if not release['draft']:
        parser.error('upload to a draft first, then publish after verification')
    assets = {item['name']: item for item in release['assets']}
    args.scratch.mkdir(parents=True, exist_ok=True)
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest = {'schema_version': 1, 'repository': args.repo, 'tag': args.tag,
                'assembly': 'Concatenate each artifact parts in listed order, then verify its SHA-256.',
                'artifacts': []}
    chunk_size = args.chunk_mib * 1024 * 1024
    for source in args.files:
        size = source.stat().st_size
        count = (size + chunk_size - 1) // chunk_size
        artifact = {'name': source.name, 'bytes': size, 'parts': [], 'complete': False}
        manifest['artifacts'].append(artifact)
        full_hash = hashlib.sha256()
        with source.open('rb') as stream:
            for index in range(count):
                body = stream.read(chunk_size)
                full_hash.update(body)
                digest = hashlib.sha256(body).hexdigest()
                name = f'{source.name}.part-{index + 1:03d}-of-{count:03d}'
                previous = assets.get(name)
                valid = (previous and previous.get('state') == 'uploaded'
                         and previous.get('size') == len(body)
                         and previous.get('digest') == 'sha256:' + digest)
                if not valid:
                    part = args.scratch / name
                    part.write_bytes(body)
                    for attempt in range(2):
                        try:
                            gh('release', 'upload', args.tag, str(part), '--repo', args.repo, '--clobber')
                            break
                        except (RuntimeError, subprocess.TimeoutExpired) as error:
                            print(json.dumps({'part': name, 'attempt': attempt + 1, 'error': str(error)}), flush=True)
                            if attempt:
                                raise
                            time.sleep(15)
                    part.unlink()
                artifact['parts'].append({'name': name, 'bytes': len(body), 'sha256': digest})
                temporary = args.manifest.with_suffix('.tmp')
                temporary.write_text(json.dumps(manifest, indent=2) + '\n')
                os.replace(temporary, args.manifest)
                print(json.dumps({'artifact': source.name, 'part': index + 1, 'of': count,
                                  'bytes': len(body), 'reused': bool(valid)}), flush=True)
        artifact['sha256'] = full_hash.hexdigest()
        artifact['complete'] = True
        temporary = args.manifest.with_suffix('.tmp')
        temporary.write_text(json.dumps(manifest, indent=2) + '\n')
        os.replace(temporary, args.manifest)
    remote = json.loads(gh('api', f'repos/{args.repo}/releases/{args.release_id}'))
    remote_assets = {item['name']: item for item in remote['assets']}
    for artifact in manifest['artifacts']:
        for part in artifact['parts']:
            actual = remote_assets.get(part['name'], {})
            assert actual.get('state') == 'uploaded' and actual.get('size') == part['bytes'], part['name']
            assert actual.get('digest') == 'sha256:' + part['sha256'], part['name']
    print(json.dumps({'complete': True, 'artifacts': len(manifest['artifacts']),
                      'parts': sum(len(item['parts']) for item in manifest['artifacts'])}), flush=True)


if __name__ == '__main__':
    main()
