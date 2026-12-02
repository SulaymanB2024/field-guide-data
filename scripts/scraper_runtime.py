#!/usr/bin/env python3
"""Run acquisition and extraction/supervision under the existing service owner."""
import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from scraper_service import WORKER


def supervise(commands):
    children = []
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True
        for child in children:
            if child.poll() is None:
                child.send_signal(signal.SIGTERM)

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    code = 0
    try:
        for command in commands:
            children.append(subprocess.Popen(command))
        while not stopping:
            finished = [child.returncode for child in children if child.poll() is not None]
            if finished:
                code = 1 if any(result != 0 for result in finished) else 0
                break
            time.sleep(0.5)
    finally:
        stop()
        deadline = time.monotonic() + 50
        for child in children:
            try:
                child.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('serve',))
    parser.add_argument('--max-requests', default='0')
    parser.add_argument('--max-bytes', default='0')
    args = parser.parse_args()
    common = [sys.executable, '-B']
    return supervise([
        common + [str(WORKER), 'serve', '--max-requests', args.max_requests, '--max-bytes', args.max_bytes],
        common + [str(Path(__file__).with_name('scraper_supervisor.py')), 'serve'],
    ])


if __name__ == '__main__':
    sys.exit(main())
