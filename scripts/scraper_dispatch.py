"""Count eligible work and publisher concentration without claiming a job."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time

from scraper_service import STATE


SQL = """
SELECT j.state,j.host,j.quality_category,
  CASE WHEN j.host IS NULL OR j.attempts IS NULL OR j.due IS NULL THEN 'incomplete'
       WHEN j.attempts>=3 THEN 'exhausted'
       WHEN j.host IN (SELECT host FROM holds) THEN 'held_host'
       WHEN j.due>? THEN 'not_due'
       WHEN coalesce(h.next_due,0)>? THEN 'host_cooldown'
       WHEN j.host NOT IN (SELECT host FROM holds) THEN 'eligible'
       ELSE 'unknown_hold' END AS gate,
  count(*)
FROM jobs j LEFT JOIN host_schedule h ON h.host=j.host
WHERE j.state IN ('ready','retry','normal_ready')
GROUP BY 1,2,3,4
"""


def audit(path, now=None):
    now = time.time() if now is None else now
    status, gates, eligible, roles = Counter(), Counter(), Counter(), Counter()
    hosts = defaultdict(set)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        for state, host, category, gate, count in db.execute(SQL, (now, now)):
            status[state] += count
            gates[gate] += count
            if host:
                hosts[gate].add(host)
            if gate == "eligible":
                eligible[host] += count
                roles[category or "unclassified"] += count
    return dict(
        snapshot=datetime.fromtimestamp(now, timezone.utc).isoformat(),
        nominal=sum(status.values()), states=dict(status), gates=dict(gates),
        host_counts={k: len(v) for k, v in hosts.items()},
        eligible=sum(eligible.values()), eligible_hosts=len(eligible), eligible_roles=dict(roles),
        largest_publishers=[dict(host=h, jobs=n) for h, n in eligible.most_common(10)],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=STATE / "queue.sqlite")
    print(json.dumps(audit(parser.parse_args().database), sort_keys=True))
