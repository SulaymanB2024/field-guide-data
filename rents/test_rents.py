import json, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import by_hand, plan_rents, pull

JONAH = '<script id="jd-fp-data-script-app">' + json.dumps({'floorplans': [
    {'title': 'A1', 'bedrooms': '1', 'bathrooms': '1', 'square_feet': 600, 'availability_count': 2,
     'price_entity': {'adjusted': {'low_no_fees': 1200, 'high_no_fees': 1300}}},
    {'title': 'B1', 'bedrooms': '2', 'bathrooms': '2', 'square_feet': 900, 'availability_count': 0,
     'price_entity': {'adjusted': {'low_no_fees': 1700}}}]}) + '</script>'
SCHEMA = '<script type="application/ld+json">' + json.dumps({'@type': 'FloorPlan', 'name': 'C2', 'numberOfBedrooms': 3,
    'offers': {'@type': 'Offer', 'price': '1,850', 'availability': 'https://schema.org/InStock'}}) + '</script>'


class Readers(unittest.TestCase):
    def test_a_plan_with_nothing_available_keeps_its_name_but_no_price(self):
        kind, plans = plan_rents.read(JONAH)
        self.assertEqual(kind, 'jonah')
        self.assertEqual([(p['name'], p['rent']) for p in plans], [('A1', 1200), ('B1', None)])

    def test_schema_prices_belong_to_their_plan(self):
        kind, plans = plan_rents.read(SCHEMA)
        self.assertEqual((kind, plans[0]['name'], plans[0]['beds'], plans[0]['rent']), ('schema', 'C2', 3, 1850))

    def test_sold_out_schema_offer_has_no_price(self):
        self.assertIsNone(plan_rents.read(SCHEMA.replace('InStock', 'SoldOut'))[1][0]['rent'])

    def test_a_price_without_a_plan_is_not_read(self):
        self.assertEqual(plan_rents.read('<p>Rents from $900</p>'), (None, []))


class ByHand(unittest.TestCase):
    LINES = ['@ town:oak | https://oak.example/plans | per-person | month | s | Fall 2027', '2×2 | 2 | 2 | 885 | 760']

    def check(self, text):
        return by_hand.check(self.LINES, [('https://oak.example/plans', ['town:oak'], '2026-12-22', by_hand.plain(text))])

    def test_a_line_holds_while_its_amount_is_beside_its_plan(self):
        out, problems = self.check('2x2 885 sq ft from $760')
        self.assertEqual(problems, [])
        self.assertEqual(out['town:oak']['plans'][0]['rent'], 760)
        self.assertEqual(out['town:oak']['plans'][0]['term'], 'Fall 2027')

    def test_a_changed_price_drops_the_line(self):
        out, problems = self.check('2x2 885 sq ft from $790')
        self.assertEqual(out, {})
        self.assertEqual(len(problems), 1)


class Merge(unittest.TestCase):
    def merge(self, old):
        with tempfile.TemporaryDirectory() as folder:
            work, repo = Path(folder, 'work'), Path(folder, 'repo')
            work.mkdir(); (repo / 'data').mkdir(parents=True)
            plan = plan_rents.read(SCHEMA)[1]
            (work / 'read.json').write_text(json.dumps([{'url': 'https://oak.example/plans', 'ids': ['town:oak'],
                'checked': '2026-12-22', 'kind': 'schema', 'plans': plan}]))
            (work / 'by_hand.json').write_text('{}')
            (repo / 'data/advertised-rents.json').write_text(json.dumps({'oak': old}))
            subprocess.run([sys.executable, '-I', str(HERE / 'merge.py'), str(work), 'town', str(repo), '--write'],
                           check=True, capture_output=True)
            return json.loads((repo / 'data/advertised-rents.json').read_text())['oak']

    def row(self, checked, source='https://oak.example/plans'):
        return {'label': 'C2 · 3 bed', 'amount': 1700, 'basis': 'per-unit', 'period': 'month', 'starting': True,
                'checked': checked, 'source': source}

    def test_an_older_row_from_the_same_site_is_replaced(self):
        self.assertEqual([r['amount'] for r in self.merge([self.row('2026-11-01')])], [1850])

    def test_a_row_checked_the_same_day_is_kept(self):
        self.assertEqual([r['amount'] for r in self.merge([self.row('2026-12-22')])], [1700])

    def test_a_row_from_another_site_is_kept(self):
        self.assertEqual([r['amount'] for r in self.merge([self.row('2026-11-01', 'https://elm.example/')])], [1700, 1850])


class Batches(unittest.TestCase):
    def test_batches_stay_under_the_size_and_count_limits(self):
        self.assertEqual(list(pull.batches({'a': 6, 'b': 6, 'c': 1}, most=10)), [['a'], ['b', 'c']])
        self.assertEqual(list(pull.batches({'a': 1, 'b': 1, 'c': 1}, count=2)), [['a', 'b'], ['c']])


if __name__ == '__main__': unittest.main()
