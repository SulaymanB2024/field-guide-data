#!/usr/bin/env python3
"""Create the raw, CSV and database release downloads without recompressing gzip files."""
import argparse
import gzip
import json
import shutil
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_ASSET_BYTES = 2_000_000_000


def tree(root, path):
    return sorted(p.relative_to(root) for p in (root / path).rglob('*')
                  if p.is_file() and not p.name.startswith('.') and not p.name.endswith('.tmp'))


def clean_archive_entry(info):
    info.uid = info.gid = 0
    info.uname = info.gname = ''
    return info


def write_tar(root, path, files):
    temporary = path.with_name(path.name + '.tmp')
    with tarfile.open(temporary, 'w', format=tarfile.USTAR_FORMAT) as archive:
        for filename in sorted(set(files)):
            archive.add(root / filename, arcname=filename.as_posix(), filter=clean_archive_entry)
    with tarfile.open(temporary) as archive:
        entries = {entry.name: entry for entry in archive}
        if set(entries) != {p.as_posix() for p in files}:
            raise ValueError(f'Archive contents differ from expected contents for {path}')
        for filename in files:
            entry = entries[filename.as_posix()]
            if entry.size != (root / filename).stat().st_size:
                raise ValueError(f'Archive size mismatch for {filename}')
        manifest_entry = archive.extractfile('data/manifest.json')
        if manifest_entry is None or not json.load(manifest_entry)['counts']['indexed_records']:
            raise ValueError(f'Could not read the manifest in {path}')
    finish(temporary, path)


def finish(temporary, path):
    if temporary.stat().st_size >= MAX_ASSET_BYTES:
        raise ValueError(f'{path.name} exceeds the release asset size limit')
    temporary.replace(path)
    print(f'{path.name}: {path.stat().st_size:,} bytes', flush=True)


def build(root, directory):
    directory.mkdir(parents=True, exist_ok=True)
    common = [Path(p) for p in ('data/manifest.json', 'README.md', 'DATA_LICENSE.md', 'LICENSE',
                                'docs/SCHEMA.md', 'scripts/read_database.py')]
    write_tar(root, directory / 'field-guide-raw.tar', [*common, *tree(root, 'data/raw')])
    write_tar(root, directory / 'field-guide-tables.tar', [*common, *tree(root, 'data/tables')])
    database = root / '.build/field-guide.sqlite'
    path = directory / 'field-guide.sqlite.gz'
    temporary = path.with_name(path.name + '.tmp')
    with database.open('rb') as source, temporary.open('wb') as raw:
        with gzip.GzipFile(fileobj=raw, filename=database.name, mode='wb', compresslevel=1, mtime=0) as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
    with gzip.open(temporary, 'rb') as source:
        if source.read(16) != b'SQLite format 3\x00':
            raise ValueError(f'Invalid SQLite data in {temporary}')
        size = 16
        while block := source.read(1024 * 1024):
            size += len(block)
        if size != database.stat().st_size:
            raise ValueError(f'Incomplete SQLite gzip at {temporary}')
    finish(temporary, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    build(args.root, args.output or args.root / '.build/release')


if __name__ == '__main__':
    main()
