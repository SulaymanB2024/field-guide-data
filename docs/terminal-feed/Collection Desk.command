#!/bin/zsh
exec /usr/bin/env python3 "${0:A:h}/../../scripts/scraper_feed.py" "$@"
