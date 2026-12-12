"""Offline replay for approved CMS, WordPress and Yugo leasing sources."""

import argparse
import json

from replay_retained import replay_retained
from scraper_leasing import CMS_PROPERTIES, WP_HOSTS, endpoint, leasing_records
from scraper_service import STATE


def replay(root, apply=False):
    globs = tuple(f"https://{host}/wp-json/wp/v2/floorplan*" for host in sorted(WP_HOSTS))
    globs += tuple(f"https://{host}/CmsSiteManager/callback.aspx*" for host in sorted(CMS_PROPERTIES))
    globs += ("https://yugo.com/en-gb/tenancyOptionsBySSId*",)
    return replay_retained(root, apply, globs=globs, accepts=endpoint, parse=leasing_records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Restore verified raw responses and load observations")
    args = parser.parse_args()
    report = replay(STATE, args.apply)
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(int(bool(report["failed"])))
