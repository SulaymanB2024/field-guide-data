# Rents by floor plan

The collector stores each page whose prices changed. These scripts read those pages, tie each rent to its floor plan, and put the result into a guide's `data/advertised-rents.json` and `data/media.json`.

```bash
python3 rents/pull.py WORK                              # current pages from the collector; needs a wrangler login and the collector's admin token
python3 -I rents/by_hand.py WORK                        # re-checks the rents a person read
python3 -I rents/merge.py WORK GUIDE GUIDE_REPO         # shows what would change; add --write to save it
python3 rents/test_rents.py
```

`WORK` is any folder outside this repository. It fills with other people's web pages, so don't commit or publish it.

- `plan_rents.py` reads four kinds of floor-plan data: Jonah Digital, UNT off-campus listings, Entrata and schema.org. A plan with nothing available gets no price.
- `by_hand.txt` holds rents from pages a script can't read. A line is used only while its amount still sits beside its plan on the latest stored page.
- `merge.py` never replaces a row the guide checked on the same day or later. The tables at its top record which places are priced per person, which rows are left out and why.

A guide's older plan list (`plans` in its `data/housing.json`, `data/housing-evidence.json` or `data/housing/lease-offers.json`) overrides these rents on the page. After a build, check that each changed listing shows its new rents.

Before each run, read the preview: a property that is new to the tables may be priced per person while its page data only says "price".

First used on December 22, 2026 for Lubbock, Denton, West Lafayette, Orlando, San Marcos and College Station: 85 properties, 42 of them with rents for the first time.
