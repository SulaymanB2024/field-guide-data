# UCF program evidence

Run `python3 -B scripts/ucf_programs.py "$new_private_file"` to index program headings from the local collector. Run it again with `--verify` to compare every observation and exclusion against retained text. Both commands accept `--queue /path/to/queue.sqlite`. Existing files are never replaced.

Each source retains its URL, published title, document ID, original SHA, capture time and extraction status. Indexed entries include the program type, college, exact excerpt, text hash and half-open character offsets. Where the tuition labels, both amounts, common unit and section boundary are intact, the excerpt also carries the department and the two amounts in published order. The text reader cannot prove table-column alignment. Check the original page to confirm residency, effective dates and charges before quoting a student rate.

On December 11 the replay verified 377 program summaries from 380 retained documents. Two modal URLs were excluded. An MBA page with a different layout stayed unmatched. The program blocks included 283 per-credit-hour pairs and one per-year pair. Another 93 lacked a complete rate pair. Null amounts stay unknown. These counts describe a private research snapshot of retained pages, with no public admission or refresh requests.
