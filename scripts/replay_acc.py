"""One-off, offline replay of complete ACC JSON held in the collector's text index."""
import argparse
import json

import scraper_supervisor as s
from replay_retained import recover, replay_retained, restore
from scraper_acc import PREFIX, acc_records, acc_url


def replay(root, apply=False):
    return replay_retained(root, apply, globs=(PREFIX + '*',), accepts=acc_url, parse=acc_records)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Restore verified originals and load source rows')
    args = parser.parse_args()
    report = replay(s.STATE, args.apply)
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(int(bool(report['failed'])))
