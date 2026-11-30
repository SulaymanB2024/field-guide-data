#!/usr/bin/env python3
"""Upload large research snapshots through normal authenticated gh, one bounded part at a time."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import time
from urllib.parse import quote
from network_guard import request, command_environment


def gh(*args, bounded_bytes=None):
    with request('private-release-transfer', _transfer_bytes=bounded_bytes):
        environment = command_environment()
        environment['GH_HOST'] = 'github.com'
        result = subprocess.run(['gh', *args], text=True, capture_output=True,
                                timeout=55 if bounded_bytes is not None else 180, env=environment)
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
    parser.add_argument('--bounded-transfer', action='store_true',
                        help='private draft release only; <=8 MiB parts, one upload per two minutes')
    parser.add_argument('files', type=Path, nargs='+')
    args = parser.parse_args()
    if not 1 <= args.chunk_mib <= (8 if args.bounded_transfer else 32):
        parser.error('--chunk-mib must be 1–8 in bounded mode, otherwise 1–32')
    if not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+',args.repo):
        parser.error('repository must be owner/name')
    metadata = {'bounded_bytes': 0} if args.bounded_transfer else {}
    repository = json.loads(gh('api', f'repos/{args.repo}', '--jq', '{private:.private,full_name:.full_name}', **metadata))
    if repository.get('private') is not True or repository.get('full_name','').lower() != args.repo.lower():
        parser.error('research archives require the exact private repository')
    release = json.loads(gh('api', f'repos/{args.repo}/releases/{args.release_id}', **metadata))
    if not release['draft']:
        parser.error('upload to a draft first, then publish after verification')
    if release.get('tag_name') != args.tag or release.get('id') != args.release_id:
        parser.error('private release identity differs')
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
                    for attempt in range(1 if args.bounded_transfer else 2):
                        try:
                            if args.bounded_transfer:
                                if previous:
                                    raise RuntimeError('Existing asset differs; review it before replacement: '+name)
                                endpoint = f'https://uploads.github.com/repos/{args.repo}/releases/{args.release_id}/assets?name={quote(name,safe="")}'
                                uploaded = json.loads(gh('api', endpoint, '--method', 'POST',
                                    '-H', 'Content-Type: application/octet-stream', '--input', str(part), bounded_bytes=len(body)))
                                if (uploaded.get('state') != 'uploaded' or uploaded.get('size') != len(body)
                                        or uploaded.get('digest') != 'sha256:' + digest):
                                    raise RuntimeError('Uploaded asset digest or size differs: '+name)
                                assets[name] = uploaded
                            else:
                                gh('release', 'upload', args.tag, str(part), '--repo', args.repo, '--clobber')
                            break
                        except (RuntimeError, subprocess.TimeoutExpired) as error:
                            print(json.dumps({'part': name, 'attempt': attempt + 1, 'error': str(error)}), flush=True)
                            if attempt or args.bounded_transfer:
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
    remote = json.loads(gh('api', f'repos/{args.repo}/releases/{args.release_id}', **metadata))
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
