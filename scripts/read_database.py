#!/usr/bin/env python3
"""Open a read-only SQLite connection with a view exposing full record JSON."""
import argparse
import json
import sqlite3
import zlib
from functools import lru_cache
from pathlib import Path


def connect(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)

    @lru_cache(maxsize=4)
    def unpack_block(payload):
        return zlib.decompress(payload).split(b'\n')

    def record_json(payload, offset):
        return unpack_block(payload)[offset].decode('utf-8')

    db.create_function('unpack_record', 2, record_json, deterministic=True)
    db.execute('''
        CREATE TEMP VIEW record_payloads AS
        SELECT r.*, unpack_record(b.jsonl_zlib, r.row_number-b.first_row) AS record_json
        FROM records r JOIN record_blocks b USING (block_id)
    ''')
    return db


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('sql')
    args = parser.parse_args()
    with connect(args.database) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute(args.sql):
            print(json.dumps(dict(row), ensure_ascii=False))


if __name__ == '__main__':
    main()
