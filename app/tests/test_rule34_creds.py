import unittest
from sources.booru_extra_sources import Rule34Source as R

class Creds(unittest.TestCase):
    def test_pasted_string(self):
        self.assertEqual(R.clean_credentials("&api_key=abc123&user_id=42", "")[:2], ("abc123", "42"))
    def test_username_rejected(self):
        k, u, p = R.clean_credentials("abc", "someuser")
        self.assertEqual(u, ""); self.assertTrue(p)
    def test_empty_key(self):
        self.assertTrue(R.clean_credentials("&api_key=&user_id=7", "someuser")[2])
    def test_good(self):
        self.assertEqual(R.clean_credentials("k", "5"), ("k", "5", ""))
    def test_none(self):
        self.assertEqual(R.clean_credentials("", ""), ("", "", ""))
    def test_mode(self):
        self.assertEqual(R("k", "5")._mode, "dapi")
        self.assertEqual(R("&api_key=&user_id=7", "name")._mode, "html")
