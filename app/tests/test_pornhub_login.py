"""Pornhub Photos and GIFs need a logged-in session, offline: python -m unittest tests.test_pornhub_login"""
import unittest
from unittest import mock

from sources.json_board import ApiError
from sources.pornhub_source import PornhubGifsSource, PornhubImagesSource


class Page:
    def __init__(self, url, body=b"<html></html>"):
        self._url, self._body = url, body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body

    def geturl(self):
        return self._url


def sent_to_home(req, timeout=0):
    return Page("https://www.pornhub.com/")


class Login(unittest.TestCase):
    def test_cookie_and_browser_id_are_sent(self):
        seen = {}

        def opener(req, timeout=0):
            seen.update(req.headers)
            return Page(req.full_url, b"<a href='/gif/1'>x</a>")
        s = PornhubGifsSource(cookie="a=1; b=2", user_agent="MyBrowser/1")
        s._wait = lambda: None
        with mock.patch("urllib.request.urlopen", opener):
            self.assertIn("/gif/1", s._html("https://www.pornhub.com/gifs/search?search=x", "https://www.pornhub.com/gifs"))
        self.assertEqual(seen["Cookie"], "a=1; b=2")
        self.assertEqual(seen["User-agent"], "MyBrowser/1")

    def test_a_visitor_sent_to_the_home_page_gets_a_clear_message(self):
        for cls in (PornhubGifsSource, PornhubImagesSource):
            s = cls()
            s._wait = lambda: None
            with mock.patch("urllib.request.urlopen", sent_to_home):
                with self.assertRaises(ApiError) as cm:
                    s._html("https://www.pornhub.com/gifs/search?search=x", "https://www.pornhub.com/gifs")
            self.assertIn("Connect browser", str(cm.exception))
            self.assertNotIn("no longer works", str(cm.exception))

    def test_an_expired_login_says_so(self):
        s = PornhubGifsSource(cookie="old=1")
        s._wait = lambda: None
        with mock.patch("urllib.request.urlopen", sent_to_home):
            with self.assertRaises(ApiError) as cm:
                s._html("https://www.pornhub.com/gifs", "https://www.pornhub.com/")
        self.assertIn("no longer works", str(cm.exception))

    def test_a_pasted_key_field_counts_as_the_cookie(self):
        self.assertEqual(PornhubImagesSource(api_key="x=y").cookie, "x=y")

    def test_one_saved_login_serves_photos_and_gifs(self):
        from core import settings
        out = settings.credentials_for({"credentials": {"pornhub_images": {"cookie": "c=1", "user_agent": "U"}}})
        self.assertEqual(out["pornhub_gifs"], out["pornhub_images"])


if __name__ == "__main__":
    unittest.main()
