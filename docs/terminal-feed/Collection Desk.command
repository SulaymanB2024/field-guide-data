#!/bin/zsh
if [[ -t 1 && ${TERM_PROGRAM:-} == Apple_Terminal ]]; then
  printf '\033[8;44;140t'
fi
exec /usr/bin/env python3 "${0:A:h}/../../scripts/scraper_feed.py" "$@"
