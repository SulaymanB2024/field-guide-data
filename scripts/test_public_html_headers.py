"""Offline contract for the narrowly allowed document representation."""
import unittest
import bounded_http as b

URL = 'https://source.example/public-pricing'


class HtmlAccept(unittest.TestCase):
    def test_exact_html_negotiation_and_existing_hints(self):
        self.assertEqual(b.validate_source_headers(URL, {
            'accept': 'text/html', 'X-Requested-With': 'XMLHttpRequest',
            'Referer': URL}), {'Accept': 'text/html', 'X-Requested-With': 'XMLHttpRequest', 'Referer': URL})

    def test_default_is_unchanged(self):
        self.assertEqual(b.validate_source_headers(URL), {})

    def test_other_values_duplicates_credentials_and_injection_rejected(self):
        for headers in ({'Accept': '*/*'}, {'Accept': 'application/json'},
                        {'Accept': 'text/html,application/json'}, {'Accept': 'text/html\r\nCookie: session'},
                        {'Accept': 'text/html', 'accept': 'text/html'},
                        {'Accept': 'text/html', 'Cookie': 'session'},
                        {'Accept': 'text/html', 'Authorization': 'Bearer test'},
                        {'Accept': 'text/html', 'Referer': 'https://foreign.example/'}):
            with self.subTest(headers=headers), self.assertRaises(ValueError):
                b.validate_source_headers(URL, headers)


if __name__ == '__main__':
    unittest.main()
