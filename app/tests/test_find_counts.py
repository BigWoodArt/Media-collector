"""Find counts for the newer sites (rough sizes; no network)."""
import json
import unittest
from unittest import mock

from sources import SOURCE_BY_ID


def run(sid, q, text="", hdrs=None):
    cls = SOURCE_BY_ID[sid]
    with mock.patch.object(cls, "_suggest_get", lambda url, headers=None: (text, hdrs or {})), \
         mock.patch.object(cls, "_suggest_json", lambda url, headers=None: []):
        return cls.suggest(q)[0]


class Counts(unittest.TestCase):
    def test_elitebabes_word_total(self):
        r = run("elitebabes", "blonde", "[]", {"X-WP-Total": "16659"})
        self.assertEqual(r["count"], 16659)

    def test_elitebabes_no_total(self):
        self.assertIsNone(run("elitebabes", "blonde", "[]", {})["count"])

    def test_pictoa_estimate(self):
        a = ('<a href="https://www.pictoa.com/albums/a-set/">x</a> https://t1.pictoa.com/media/galleries/a/1.jpg '
             '<a href="https://www.pictoa.com/albums/b-set/">y</a> https://t1.pictoa.com/media/galleries/b/2.jpg '
             '<a href="/page2.html?s=x">2</a><a href="/page9.html?s=x">9</a>')
        r = run("pictoa", "blonde", a)
        self.assertEqual((r["count"], r["approx"]), (18, "~"))

    def test_pictoa_unreadable(self):
        self.assertIsNone(run("pictoa", "blonde", "<html></html>")["count"])

    def test_porngif_page_count(self):
        r = run("porngif", "x", '<img src="https://porngif.xxx/gif/11.gif"><img src="gif/12.gif">')
        self.assertEqual(r["count"], 2)

    def test_pornhub_at_least(self):
        r = run("pornhub_gifs", "x", '<a href="/gif/1"></a><a href="/gif/2"></a>')
        self.assertEqual((r["count"], r["approx"]), (2, "+"))
        r = run("pornhub_images", "x", '<a href="/album/5"></a><a href="/album/5"></a><a href="/album/6"></a>')
        self.assertEqual(r["count"], 2)

    def test_display(self):
        try:
            from ui.collector_app import short
        except ImportError:
            self.skipTest("tkinter not available")
        self.assertEqual(short(18, "~"), "~18")
        self.assertEqual(short(30, "+"), "30+")
        self.assertEqual(short(1500), "1500")

    def test_flows_through_find(self):
        from core.collector import suggest_all
        cls = SOURCE_BY_ID["pictoa"]
        with mock.patch.object(cls, "suggest", classmethod(lambda c, q: [
                {"value": q, "label": "Pictoa " + q, "count": 40, "approx": "~", "nofilter": True}])):
            r = suggest_all("x", ["pictoa"], min_count=100)
        self.assertEqual(r[0]["approx"], "~")

if __name__ == "__main__":
    unittest.main()
