# Public listing evidence

The standing supervisor reads verified HTML from registered property unit and plan pages and AppFolio listing details. It keeps application fees, deposits, admin fees and printed rents separate. A monthly display, base rent and starting price have different fields. An installment or unlabeled amount never inherits a monthly cadence. The payer basis and all-in cost remain unknown. Dates such as “Now” or “Jan 05” refer only to the original observation. No year is filled in.

A property unit key consists of host, printed building and unit. An AppFolio key consists of operator host and listing UUID. The same property can have several listings. These counts do not establish unique buildings or independent corporate owners. Repeated observations and conflicting prices stay attached to the documents and clocks that supplied them.

## Offline replay

Run with the standing collector Python in the data checkout. Use a fresh private path for each snapshot.

```sh
python3 -B scripts/listing_evidence.py "$PRIVATE_DIR/listings.json"
python3 -B scripts/listing_evidence.py "$PRIVATE_DIR/listings.json" --verify
python3 -B scripts/retained_listings.py
```

The first command reads complete, non-archive guarded captures through the explicit full-text document link. Text offsets are Unicode character positions in the saved text. The source body digest is separate from its text digest. The snapshot never overwrites an existing file. Verification replays through the original document boundary and fails on a changed result. No network request or refresh follows this replay.

The third command checks local originals in the closed UT collection. It requires matching registry ID, exact destination, original capture time, SHA-256, decoded length, a closed HTML document, a known publisher and recognized listing evidence. Legacy completeness is reconstructed from those checks. The original receipts do not provide a separate completeness flag. Redirects and unresolved layouts stay outside staging. No campus or property association transfers from a source assignment.

After the updated supervisor is running, the same command with `--apply` calls the existing source indexer. It registers only missing originals under `retained_public_listing_v1`. The supervisor extracts those documents as history, independently of live jobs and without creating refresh contracts. Verify with a repeat preview, a zero pending count and `python3 -B scripts/scraper_integrity.py`. The private source_records view retains the URL, evidence spans, source SHA, registry ID, original clock and raw path. The source index never authorizes publication.
