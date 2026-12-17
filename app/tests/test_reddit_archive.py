"""Reddit through the Arctic Shift archive, offline: python -m unittest tests.test_reddit_archive"""
import threading
import time
import unittest
from unittest import mock

from sources.reddit_source import RedditSource


def post(i, score=1, **kw):
    p = {"id": f"p{i}", "title": f"title {i}", "permalink": f"/r/aww/comments/p{i}/title_{i}/", "score": score,
         "url": f"https://i.redd.it/p{i}.jpeg", "created_utc": 1_800_000_000 - i, "domain": "i.redd.it"}
    p.update(kw)
    return p


class Entries(unittest.TestCase):
    def test_image_post_reads_like_a_feed_entry(self):
        e = RedditSource._entry_from_post(post(1, preview={"images": [{"source": {"url": "https://preview.redd.it/p1.jpeg?width=9&amp;s=x"}}]}))
        self.assertEqual(e["link"], "https://www.reddit.com/r/aww/comments/p1/title_1/")
        self.assertEqual(RedditSource.extract_submission_link(e["content_html"]), "https://i.redd.it/p1.jpeg")
        cands = RedditSource().build_candidates(e)
        self.assertEqual(cands[0][0], "https://i.redd.it/p1.jpeg")
        self.assertEqual(cands[0][3], "image")

    def test_video_post_tries_the_archive_link_then_cmaf_then_dash(self):
        p = post(2, url="https://v.redd.it/abc123", is_video=True, domain="v.redd.it",
                 media={"reddit_video": {"fallback_url": "https://v.redd.it/abc123/CMAF_1080.mp4?source=fallback"}})
        urls = [c[0] for c in RedditSource().build_candidates(RedditSource._entry_from_post(p))]
        self.assertEqual(urls[0], "https://v.redd.it/abc123/CMAF_1080.mp4")
        self.assertIn("https://v.redd.it/abc123/CMAF_480.mp4", urls)
        self.assertIn("https://v.redd.it/abc123/DASH_480.mp4", urls)
        self.assertLess(urls.index("https://v.redd.it/abc123/CMAF_480.mp4"), urls.index("https://v.redd.it/abc123/DASH_1080.mp4"))


class Archive(unittest.TestCase):
    def run_sort(self, sort, posts, time_range="week"):
        s = RedditSource()
        asked = []

        def get(params, log, stop):
            asked.append(dict(params))
            return list(posts) if len(asked) == 1 else []
        with mock.patch.object(RedditSource, "_archive_get", side_effect=get):
            return s, s.archive_entries("aww", sort, time_range, lambda *a: None, threading.Event()), asked

    def test_top_orders_by_score_and_limits_the_period(self):
        _, entries, asked = self.run_sort("Top", [post(1, 5), post(2, 50), post(3, 20)])
        self.assertEqual([e["link"].split("/")[6] for e in entries], ["p2", "p3", "p1"])
        self.assertGreater(asked[0]["after"], time.time() - 8 * 86400)

    def test_new_keeps_the_archives_order_and_asks_once(self):
        _, entries, asked = self.run_sort("New", [post(1, 5), post(2, 50)])
        self.assertEqual([e["link"].split("/")[6] for e in entries], ["p1", "p2"])
        self.assertEqual(len(asked), 1)
        self.assertNotIn("after", asked[0])

    def test_removed_text_and_repeated_posts_are_dropped(self):
        posts = [post(1), post(1), post(2, removed_by_category="moderator"), post(3, is_self=True), post(4)]
        _, entries, _ = self.run_sort("New", posts)
        self.assertEqual([e["link"].split("/")[6] for e in entries], ["p1", "p4"])

    def test_unreachable_archive_gives_none_so_the_feed_is_tried(self):
        with mock.patch.object(RedditSource, "_archive_get", return_value=None):
            self.assertIsNone(RedditSource().archive_entries("aww", "New", "", lambda *a: None, threading.Event()))

    def test_a_full_page_asks_for_the_next_older_one(self):
        full = [post(i) for i in range(100)]
        _, _, asked = self.run_sort("Hot", full)
        self.assertEqual(len(asked), 2)
        self.assertEqual(asked[1]["before"], min(p["created_utc"] for p in full))


class Gallery(unittest.TestCase):
    def test_photos_keep_the_real_extension_and_album_order(self):
        p = post(5, is_gallery=True, url="https://www.reddit.com/gallery/p5",
                 gallery_data={"items": [{"media_id": "b"}, {"media_id": "a"}]},
                 media_metadata={"a": {"status": "valid", "m": "image/jpg", "s": {"u": "https://preview.redd.it/a.jpeg?x=1&amp;y=2"}},
                                 "b": {"status": "valid", "m": "image/png", "s": {"u": "https://preview.redd.it/b.png?x=1"}}})
        s = RedditSource()
        s._archive_posts["p5"] = p
        self.assertEqual(s.resolve_gallery("p5", lambda *a: None),
                         [("https://i.redd.it/b.png", ".png"), ("https://i.redd.it/a.jpeg", ".jpeg")])


if __name__ == "__main__":
    unittest.main()
