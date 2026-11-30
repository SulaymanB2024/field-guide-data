#!/usr/bin/env python3
"""Refresh one public status page through the existing configured transport guard."""
from datetime import datetime, timezone
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit


READ_STATUS = r"""
const origin = process.argv[1];
const response = await fetch(new URL('/v1/status?limit=1', origin), {
  method: 'GET', redirect: 'error', signal: AbortSignal.timeout(12000)
});
if (!response.ok) throw Error('status_http_' + response.status);
let bytes = 0; const chunks = [];
for await (const chunk of response.body) {
  bytes += chunk.length;
  if (bytes > 131072) throw Error('status_size_limit');
  chunks.push(chunk);
}
const data = JSON.parse(Buffer.concat(chunks).toString('utf8'));
if (!data.collector || !data.daily_usage || !Array.isArray(data.sources)) throw Error('status_schema');
process.stdout.write(JSON.stringify(data));
"""


def refresh(origin, output, guard, runner=subprocess.run):
    parsed = urlsplit(origin)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.port not in (None,443) or parsed.path not in ('','/') or parsed.query or parsed.fragment):
        raise ValueError('Expected a public HTTPS origin without credentials or paths')
    if not getattr(guard,'_transport_probe',None):
        raise PermissionError('Run through the existing transport bootstrap')
    environment = guard.command_environment()
    environment['NODE_USE_ENV_PROXY'] = '1'
    with guard.request('command'):
        result = runner(['node','--input-type=module','-e',READ_STATUS,origin],env=environment,
                        capture_output=True,text=True,timeout=18)
    if result.returncode:
        raise RuntimeError('Status refresh failed; no snapshot replaced')
    data = json.loads(result.stdout)
    if not isinstance(data,dict) or not isinstance(data.get('sources'),list) or not isinstance(data.get('daily_usage'),dict):
        raise ValueError('Unrecognized status response')
    data['checked_at'] = datetime.now(timezone.utc).isoformat()
    output = Path(output).expanduser()
    output.parent.mkdir(parents=True,exist_ok=True)
    temporary = output.with_name(output.name+f'.{os.getpid()}.tmp')
    temporary.write_text(json.dumps(data,indent=2)+'\n')
    temporary.chmod(0o600)
    temporary.replace(output)
    return {'updated_at':data['checked_at'],'page_sources':len(data['sources'])}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin',required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    try:
        import network_guard
        result=refresh(args.origin,args.output,network_guard)
        print(json.dumps(result))
        return 0
    except Exception as error:
        # Do not expose response bodies, command environment or credentials.
        print(type(error).__name__,file=sys.stderr)
        return 75


if __name__=='__main__':
    raise SystemExit(main())
