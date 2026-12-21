"""Generate a companion table for the November 2026 public CSV. Offline only."""
from pathlib import Path
import csv
import gzip
import re

ROOT = Path(__file__).resolve().parents[1] / "data"
UNITS = {
    "per person": "person", "one-person rate": "person", "for one person": "person",
    "per bedroom": "bedroom", "per apartment": "apartment",
    "whole apartment": "apartment", "whole place": "whole place",
}


def classify(label):
    if label in UNITS:
        return UNITS[label], "as labeled"
    if label == "payer scope unconfirmed":
        return "", "unconfirmed"
    if not label:
        return "", "missing"
    if re.fullmatch(r"Checked [A-Za-z]+ [0-9]+", label):
        return "", "date in unit field"
    if re.fullmatch(r"[0-9]+ floor plans", label):
        return "", "plan count in unit field"
    raise ValueError(f"Review new payer label {label!r} before publishing")


def main():
    with gzip.open(ROOT / "tables/room_quotes.csv.gz", "rt", newline="", encoding="utf8") as f:
        rows = list(csv.DictReader(f))
    keys = ["campus", "property_id", "quote_id", "amount", "payer_basis", "payment_period",
            "payment_count", "lease_dates", "checked_at", "source_url"]
    output = []
    for n, row in enumerate(rows, 1):
        unit, status = classify(row["payer_basis"])
        output.append([n, unit, status] + [row[k] for k in keys])
    with (ROOT / "quote-units.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f, lineterminator=chr(10))
        writer.writerow(["data_row", "unit", "unit_status"] + keys)
        writer.writerows(output)


if __name__ == "__main__":
    main()
