"""Luscious source, offline: the site is replaced by a small fake."""
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from sources.luscious_source import LusciousSource, album_id, picture_url


def album(aid, title, tags=()):
    return {"id": aid, "title": title, "number_of_pictures": 3, "tags": [{"text": t} for t in tags],
            "genres": [], "audiences": [], "content": None}


def picture(pid, **extra):
    return dict({"id": pid, "title": f"p{pid}", "is_animated": False,
                 "url_to_original": f"https://cdn.test/{pid}.jpg", "tags": [], "thumbnails": []}, **extra)


class Fake:
    def __init__(self, albums, pictures):
        self.albums, self.pictures, self.asked = albums, pictures, []

    def __call__(self, operation, query, variables, timeout=20):
        self.asked.append((operation, variables))
        if operation == "AlbumList":
            return {"album": {"list": {"info": {"total_pages": 1}, "items": self.albums}}}
        if operation == "AlbumGet":
            found = next((a for a in self.albums if a["id"] == variables["id"]), None)
            return {"album": {"get": found}}
        filters = variables["input"]["filters"][0]["value"]
        pages = self.pictures[filters]
        return {"picture": {"list": {"info": {"total_pages": len(pages)},
                                     "items": pages[variables["input"]["page"] - 1]}}}


class LusciousTests(unittest.TestCase):
    def run_fetch(self, fake, query, limit=20):
        dest = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, dest, True)
        source = LusciousSource()
        source.min_interval = 0
        with mock.patch.object(LusciousSource, "_post", staticmethod(fake)), \
                mock.patch.object(LusciousSource, "_download_bytes", lambda self, url, log=None: url.encode()):
            return source.fetch(query, limit, "date_trending", None, dest, lambda *a: None,
                                lambda *a: None, threading.Event())

    def test_album_addresses(self):
        self.assertEqual(album_id("https://www.luscious.net/albums/latex-fetish_tail_525505/"), "525505")
        self.assertEqual(album_id("https://members.luscious.net/albums/a_b_12/?x=1"), "12")
        self.assertEqual(album_id("album:77"), "77")
        self.assertEqual(album_id("latex 2024"), "")

    def test_picture_url_prefers_video_then_original(self):
        self.assertEqual(picture_url({"is_animated": True, "url_to_video": "v.mp4", "url_to_original": "o.gif"}), "v.mp4")
        self.assertEqual(picture_url({"url_to_original": "o.jpg"}), "o.jpg")
        self.assertEqual(picture_url({"thumbnails": [{"size": "small", "url": "s", "width": 9, "height": 9},
                                                     {"size": "xMax", "url": "x"}]}), "x")

    def test_word_search_takes_ten_per_album_and_skips_guarded_albums(self):
        fake = Fake([album("1", "Fine"), album("2", "Bad", ["young girls"]), album("3", "Also fine")],
                    {"1": [[picture(i) for i in range(1, 16)]], "3": [[picture(99)]]})
        got = self.run_fetch(fake, "latex")
        self.assertEqual(len(got), 11)
        self.assertNotIn("2", [v["input"]["filters"][0]["value"] for op, v in fake.asked if op.endswith("Pictures")])

    def test_album_address_reads_every_page_and_guards_picture_tags(self):
        fake = Fake([album("5", "Set")],
                    {"5": [[picture(1), picture(2, tags=[{"text": "small child"}])], [picture(3)]]})
        self.assertEqual(sorted(i.post_id for i in self.run_fetch(fake, "album:5")), ["lus_1", "lus_3"])

    def test_guarded_album_address_gives_nothing(self):
        fake = Fake([album("5", "Set", ["loli"])], {"5": [[picture(1)]]})
        self.assertEqual(self.run_fetch(fake, "album:5"), [])
        self.assertFalse([op for op, _ in fake.asked if op.endswith("Pictures")])


if __name__ == "__main__":
    unittest.main()
