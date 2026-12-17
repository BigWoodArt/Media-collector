"""Reddit through the public Arctic Shift archive (Reddit ended its RSS feeds on 2026-11-13); v.redd.it audio is
merged with ffmpeg. The old RSS route stays as a fallback."""
import os
import re
import json
import time
import random
import hashlib
import subprocess
import shutil
import html as _html
import urllib.request
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET

from sources.base import Source
from core.media_item import MediaItem
from core.winproc import quiet

ATOM_NS = "{http://www.w3.org/2005/Atom}"
ARCHIVE = "https://arctic-shift.photon-reddit.com/api"
ARCHIVE_GAP = 2.5            # seconds between archive requests; it answers "slow down" with HTTP 422 otherwise
RANGE_DAYS = {"hour": 1 / 24, "day": 1, "week": 7, "month": 30, "year": 365, "all": 365}
MIN_REQUEST_INTERVAL = 6.5  # keeps us under Reddit's ~10 req/min anonymous cap

BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"),
    "Accept-Language": "en-US,en;q=0.9",
}


class RateLimiter:
    def __init__(self, min_interval=MIN_REQUEST_INTERVAL):
        self.min_interval = min_interval
        self.last = 0.0

    notify = None          # optional log(msg, level): told when we are about to sit out Reddit rate limiting

    def wait(self):
        elapsed = time.time() - self.last
        if elapsed < self.min_interval:
            gap = self.min_interval - elapsed
            if self.notify and gap > 0.8:
                self.notify(f"WAIT|{gap:.1f}|Reddit rate limiting", "wait")
            time.sleep(gap)
        self.last = time.time()


class RedditSource(Source):
    check_timeout = 40.0        # Reddit paces requests; give the check room
    id = "reddit"
    check_query = "aww"
    category = "Reddit"
    order_choices = [
        ("hot", "Hot now", {"sort": "Hot"}),
        ("new", "New", {"sort": "New"}),
        ("rising", "Rising", {"sort": "Rising"}),
        ("top_day", "Top today", {"sort": "Top", "time_range": "day"}),
        ("top_week", "Top this week", {"sort": "Top", "time_range": "week"}),
        ("top_month", "Top this month", {"sort": "Top", "time_range": "month"}),
        ("top_year", "Top this year", {"sort": "Top", "time_range": "year"}),
        ("top_all", "Top all time", {"sort": "Top", "time_range": "all"}),
    ]
    default_order = "hot"
    order_help = ("Hot = popular right now. New = newest first. Rising = gaining votes now. Top = best of that period. "
                  "Reddit returns at most 100 posts per request: Hot and New keep refreshing, Top choices run out.")
    label = "Reddit"
    query_hint = "subreddit (e.g. cats)"
    has_media_priority = True

    @classmethod
    def _get_json(cls, url, timeout=8):
        req = urllib.request.Request(url, headers={**BROWSER_HEADERS, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception:
            return None

    @classmethod
    def _archive_json(cls, path, params, timeout=20):
        """One archive lookup (list of dicts) or None. Waits once if the archive says to slow down."""
        url = f"{ARCHIVE}/{path}?" + urllib.parse.urlencode(params)
        for attempt in (1, 2):
            req = urllib.request.Request(url, headers={"User-Agent": BROWSER_HEADERS["User-Agent"]})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = json.loads(r.read().decode("utf-8", "replace"))
                return data.get("data") if isinstance(data, dict) else None
            except urllib.error.HTTPError as e:
                if e.code in (422, 429) and attempt == 1:
                    time.sleep(6)
                    continue
                return None
            except Exception:
                return None
        return None

    @classmethod
    def _sub_exists(cls, name, timeout=8):
        hit = cls._archive_json("subreddits/search", {"subreddit": name, "limit": 1}, timeout)
        if isinstance(hit, list) and hit and isinstance(hit[0], dict) and hit[0].get("display_name"):
            return hit[0]
        return cls._sub_exists_reddit(name, timeout)

    @classmethod
    def _sub_exists_reddit(cls, name, timeout=8):
        """True when r/name is a real, readable subreddit. Tries about.json, then the RSS feed
        (the route the scraper itself uses, so it works whenever downloading does)."""
        data = cls._get_json(f"https://www.reddit.com/r/{urllib.parse.quote(name)}/about.json", timeout)
        if isinstance(data, dict) and isinstance(data.get("data"), dict) and data["data"].get("display_name"):
            return data["data"]
        req = urllib.request.Request(f"https://www.reddit.com/r/{urllib.parse.quote(name)}/.rss?limit=1",
                                     headers=BROWSER_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if r.status == 200 and b"<feed" in r.read(4000):
                    return {"display_name": name, "subscribers": None}
        except Exception:
            pass
        return None

    @classmethod
    def suggest(cls, query):
        """Subreddits for a word: an exact-name check first (cats, cat_s, 'cat ears' -> catears / cat_ears),
        then Reddit's own search. Never raises."""
        text = re.sub(r"^/?r/", "", query.strip(), flags=re.I)
        if not text:
            return []
        found = {}

        def add(d):
            name = d.get("display_name")
            if name and name.lower() not in found:
                found[name.lower()] = {"value": name, "label": f"Reddit r/{name}",
                                       "count": d.get("subscribers")}

        words = text.split()
        guesses = [text.replace(" ", "")]
        if len(words) > 1:
            guesses += ["_".join(words)]
        for g in dict.fromkeys(x for x in guesses if re.fullmatch(r"\w{2,21}", x)):
            hit = cls._sub_exists(g)
            if hit:
                add(hit)
        time.sleep(ARCHIVE_GAP)
        prefix = cls._archive_json("subreddits/search", {"subreddit_prefix": text.replace(" ", ""), "limit": 8})
        for k in prefix or []:
            if isinstance(k, dict):
                add(k)
        if len(found) >= 3:
            return list(found.values())
        qs = urllib.parse.urlencode({"q": text, "limit": 8, "include_over_18": "on", "sort": "relevance"})
        data = cls._get_json(f"https://www.reddit.com/subreddits/search.json?{qs}")
        try:
            for k in data["data"]["children"]:
                add(k.get("data") or {})
        except (TypeError, KeyError):
            pass
        if len(found) < 3:                       # second search route, in case the first is blocked
            qs = urllib.parse.urlencode({"query": text, "include_over_18": "true", "include_profiles": "false"})
            data = cls._get_json(f"https://www.reddit.com/api/subreddit_autocomplete_v2.json?{qs}")
            try:
                for k in data["data"]["children"]:
                    add(k.get("data") or {})
            except (TypeError, KeyError):
                pass
        return list(found.values())

    def __init__(self):
        self.rate_limiter = RateLimiter()
        self.ffmpeg_available = shutil.which("ffmpeg") is not None
        self._ffmpeg_warned = False
        self.seen_hashes = set()
        self._archive_posts = {}          # post id -> the archive's post (galleries are read from it)

    # ---------- networking ----------
    def _throttle(self, url=""):
        """Reddit's limit only applies to reddit.com; media hosts (redd.it, i.imgur, redgifs...) are not held back."""
        host = urllib.parse.urlparse(url).netloc.lower()
        if not url or host == "reddit.com" or host.endswith(".reddit.com"):
            self.rate_limiter.wait()

    def http_get(self, url, log, retries=2):
        for attempt in range(1, retries + 1):
            self._throttle(url)
            req = urllib.request.Request(url, headers=BROWSER_HEADERS)
            try:
                with urllib.request.urlopen(req, timeout=15) as response:
                    return response.read().decode("utf-8", errors="ignore")
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < retries:
                    log("[HTTP 429] Rate limited by Reddit, waiting 60s...", "warning")
                    log("WAIT|60|Reddit rate limiting", "wait")
                    time.sleep(60)
                    continue
                log(f"[HTTP Error {e.code}] {e.reason} -> {url}", "error")
                return None
            except Exception as e:
                if attempt < retries:
                    log(f"[Connection Error] {str(e)} - retrying...", "warning")
                    time.sleep(2)
                    continue
                log(f"[Connection Error]: {str(e)}", "error")
                return None
        return None

    def http_get_bytes(self, url, referer=None):
        self._throttle(url)
        headers = dict(BROWSER_HEADERS)
        if referer:
            headers["Referer"] = referer
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as response:
            return response.read()

    def _http_get_text(self, url, extra_headers=None, timeout=15):
        self._throttle(url)
        headers = dict(BROWSER_HEADERS)
        headers.setdefault("Accept", "application/json")
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="ignore")

    # ---------- archive feed ----------
    _archive_last = 0.0

    def _archive_get(self, params, log, stop_event):
        """One page of posts from the archive: a list, or None when it cannot be reached."""
        url = f"{ARCHIVE}/posts/search?" + urllib.parse.urlencode(params)
        for attempt in range(1, 5):
            gap = ARCHIVE_GAP - (time.time() - self._archive_last)
            if gap > 0 and stop_event.wait(gap):
                return None
            self._archive_last = time.time()
            req = urllib.request.Request(url, headers={"User-Agent": BROWSER_HEADERS["User-Agent"]})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = json.loads(r.read().decode("utf-8", "replace"))
                posts = data.get("data") if isinstance(data, dict) else None
                return posts if isinstance(posts, list) else None
            except urllib.error.HTTPError as e:
                if e.code in (422, 429, 502, 503) and attempt < 4:
                    log(f"[Reddit archive] asked to slow down (HTTP {e.code}); waiting {10 * attempt}s", "warning")
                    if stop_event.wait(10 * attempt):
                        return None
                    continue
                log(f"[Reddit archive] HTTP {e.code}", "warning")
                return None
            except ValueError:                       # an answer that is not JSON: nothing to retry
                return None
            except Exception as ex:
                if attempt < 3:
                    stop_event.wait(3)
                    continue
                log(f"[Reddit archive] {ex}", "warning")
                return None
        return None

    @staticmethod
    def _entry_from_post(p):
        """A feed-style entry from an archive post, so the RSS-era candidate code works unchanged."""
        link = "https://www.reddit.com" + (p.get("permalink") or f"/comments/{p.get('id')}/")
        url = p.get("url_overridden_by_dest") or p.get("url") or ""
        esc = lambda s: _html.escape(s, quote=True)
        body = f'<a href="{esc(link)}">[comments]</a> <a href="{esc(url)}">[link]</a>'
        if not p.get("is_video"):
            try:
                body = f'<img src="{esc(p["preview"]["images"][0]["source"]["url"])}"> ' + body
            except (KeyError, IndexError, TypeError):
                pass
        entry = {"title": p.get("title") or "media_file", "link": link, "content_html": body}
        fb = (((p.get("media") or {}).get("reddit_video") or {}).get("fallback_url") or "").split("?")[0]
        if fb:
            entry["video_fallback"] = fb
        return entry

    def archive_entries(self, sub, sort, time_range, log, stop_event):
        """Feed-style entries for r/sub from the archive; None when the archive cannot be reached.
        New/Rising: the newest posts. Hot: the last 3 days by score. Top/Controversial: the period by score
        (a post's score is the one the archive saw, so very fresh posts look lower than they are)."""
        now = int(time.time())
        params = {"subreddit": sub, "limit": 100, "sort": "desc"}
        pages = 1
        if sort in ("Top", "Controversial"):
            params["after"] = now - int(RANGE_DAYS.get(time_range, 30) * 86400)
            pages = 3
        elif sort == "Hot":
            params["after"] = now - 3 * 86400
            pages = 2
        posts = []
        for _ in range(pages):
            batch = self._archive_get(params, log, stop_event)
            if batch is None:
                if not posts:
                    return None
                break
            posts += batch
            if len(batch) < 100:
                break
            params["before"] = min(int(b.get("created_utc") or now) for b in batch)
        if sort in ("Top", "Hot"):
            posts.sort(key=lambda b: -(b.get("score") or 0))
        elif sort == "Controversial":
            posts.sort(key=lambda b: -(b.get("num_comments") or 0))
        keep, seen = [], set()
        for b in posts:
            pid = b.get("id")
            if not pid or pid in seen or b.get("removed_by_category") or b.get("is_self"):
                continue
            seen.add(pid)
            self._archive_posts[pid.lower()] = b
            keep.append(self._entry_from_post(b))
        return keep[:100]

    # ---------- feed ----------
    def build_rss_url(self, sub, sort, time_range):
        base = f"https://www.reddit.com/r/{sub}"
        if sort == "Hot":
            return f"{base}/.rss?limit=100"
        if sort == "Rising":
            return f"{base}/rising/.rss?limit=100"
        if sort == "Top":
            return f"{base}/top/.rss?t={time_range}&limit=100"
        if sort == "Controversial":
            return f"{base}/controversial/.rss?t={time_range}&limit=100"
        return f"{base}/new/.rss?limit=100"

    def parse_feed(self, xml_text, log):
        entries = []
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as e:
            log(f"[Feed Parse Error]: {str(e)}", "error")
            return entries
        for entry in root.findall(f"{ATOM_NS}entry"):
            title_el = entry.find(f"{ATOM_NS}title")
            link_el = entry.find(f"{ATOM_NS}link")
            content_el = entry.find(f"{ATOM_NS}content")
            title = title_el.text if title_el is not None else "media_file"
            link = link_el.get("href") if link_el is not None else None
            content_html = content_el.text if content_el is not None else ""
            if link:
                entries.append({"title": title, "link": link, "content_html": content_html or ""})
        return entries

    # ---------- candidate resolution ----------
    @staticmethod
    def extract_submission_link(content_html):
        if not content_html:
            return None
        m = re.search(r'href="([^"]+)">\s*(?:\[link\]|&#91;link&#93;)',
                      content_html, re.IGNORECASE)
        if not m:
            return None
        return m.group(1).replace("&amp;", "&")

    @staticmethod
    def upgrade_to_source_resolution(url):
        # Exact hostname match: a substring test would mangle external-preview.redd.it.
        host = urllib.parse.urlparse(url).hostname or ""
        if host == "preview.redd.it":
            return url.split("?")[0].replace("preview.redd.it", "i.redd.it")
        return url

    @staticmethod
    def extract_thumbnail_from_content(content_html):
        if not content_html:
            return None
        m = re.search(r'<img[^>]+src="([^"]+)"', content_html)
        if not m:
            return None
        url = m.group(1).replace("&amp;", "&")
        ext = os.path.splitext(url.split("?")[0])[1] or ".jpg"
        if ext not in (".jpg", ".jpeg", ".png", ".gif"):
            ext = ".jpg"
        return (url, ext)

    def resolve_redgifs(self, redgifs_url, log):
        m = re.search(r"redgifs\.com/(?:watch|ifr)/([A-Za-z0-9]+)",
                       redgifs_url, re.IGNORECASE)
        if not m:
            return None
        gif_id = m.group(1).lower()
        try:
            token_raw = self._http_get_text("https://api.redgifs.com/v2/auth/temporary")
            token = json.loads(token_raw).get("token")
            if not token:
                return None
            data_raw = self._http_get_text(
                f"https://api.redgifs.com/v2/gifs/{gif_id}",
                extra_headers={"Authorization": f"Bearer {token}"})
            data = json.loads(data_raw)
            urls = data.get("gif", {}).get("urls", {})
            return urls.get("hd") or urls.get("sd")
        except Exception as ex:
            log(f"   -> redgifs API error: {ex}", "warning")
            return None

    MIME_EXT = {"image/jpg": ".jpg", "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}

    @classmethod
    def parse_gallery(cls, data):
        """Photo URLs of a gallery post, in album order, from the post's JSON listing."""
        try:
            post = data[0]["data"]["children"][0]["data"]
            order = [i["media_id"] for i in post["gallery_data"]["items"]]
            meta = post["media_metadata"]
        except (KeyError, IndexError, TypeError):
            return []
        out = []
        for mid in order:
            m = meta.get(mid) or {}
            ext = cls.MIME_EXT.get(m.get("m", ""))
            # i.redd.it names the file after its real extension (.jpeg, not .jpg): read it from the picture's own link
            src = _html.unescape(str((m.get("s") or {}).get("u") or (m.get("s") or {}).get("gif") or ""))
            real = os.path.splitext(urllib.parse.urlparse(src).path)[1].lower()
            if ext and real in set(cls.MIME_EXT.values()) | {".jpeg"}:
                ext = real
            if m.get("status", "valid") == "valid" and ext:
                out.append((f"https://i.redd.it/{mid}{ext}", ext))
        return out

    def resolve_gallery(self, post_id, log):
        post = self._archive_posts.get(post_id)
        if post:
            return self.parse_gallery([{"data": {"children": [{"data": post}]}}])
        try:
            return self.parse_gallery(json.loads(
                self._http_get_text(f"https://www.reddit.com/comments/{post_id}.json?raw_json=1")))
        except Exception as ex:
            log(f"   -> gallery lookup failed: {ex}", "warning")
            return []

    def resolve_soundgasm(self, soundgasm_url, log):
        """Pull the direct .m4a URL out of a Soundgasm page."""
        try:
            html = self._http_get_text(soundgasm_url)
            m = re.search(r'(https://(?:media\.)?soundgasm\.net/sounds/[^"\'\s]+\.m4a)', html)
            return m.group(1) if m else None
        except Exception as ex:
            log(f"   -> soundgasm resolve error: {ex}", "warning")
            return None

    IMAGE_HOSTS = ("i.redd.it", "preview.redd.it", "imgur.com", "i.imgur.com", "reddit.com", "redd.it")
    REAL_IMAGE_HOSTS = ("i.redd.it", "i.imgur.com")
    MIN_IMAGE_PX = 400            # shorter side; smaller "images" are video stills or link previews
    IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp")

    def _thumbnail_ok(self, submission_url, entry):
        if not submission_url or submission_url == entry.get("link", ""):
            return True                                   # a post on Reddit itself (image/gallery post)
        parsed = urllib.parse.urlparse(submission_url)
        host = parsed.netloc.lower()
        if host == "v.redd.it":
            return False
        if os.path.splitext(parsed.path.lower())[1] in self.IMAGE_EXTS:
            return True
        return any(host == h or host.endswith("." + h) for h in self.IMAGE_HOSTS)

    def build_candidates(self, entry):
        content_html = entry.get("content_html", "")
        candidates = []
        submission_url = self.extract_submission_link(content_html)
        if submission_url and submission_url != entry.get("link", ""):
            low = submission_url.lower().split("?")[0]
            if any(low.endswith(x) for x in [".jpg", ".jpeg", ".png", ".gif"]):
                candidates.append((submission_url, os.path.splitext(low)[1],
                                    "direct submission link", "image"))
            elif low.endswith((".mp4", ".webm", ".mov", ".m4v")):
                candidates.append((submission_url, os.path.splitext(low)[1], "direct video link", "video"))
            elif low.endswith(".gifv"):
                candidates.append((submission_url[:-5] + ".mp4", ".mp4",
                                    "gifv link upgraded to mp4", "video"))
            elif "v.redd.it" in submission_url:
                m = re.search(r"v\.redd\.it/([A-Za-z0-9]+)", submission_url)
                if m:
                    vid_id = m.group(1)
                    if entry.get("video_fallback"):
                        candidates.append((entry["video_fallback"], ".mp4", "v.redd.it (archive link)", "video"))
                    for kind in ("CMAF", "DASH"):
                        for res in ("1080", "720", "480", "360", "240"):
                            candidates.append((
                                f"https://v.redd.it/{vid_id}/{kind}_{res}.mp4", ".mp4",
                                f"v.redd.it {kind}_{res}", "video"))
            elif "redgifs.com" in submission_url.lower():
                redgifs_video = self.resolve_redgifs(submission_url, lambda *_: None)
                if redgifs_video:
                    candidates.append((redgifs_video, ".mp4", "redgifs API", "video"))
            elif "soundgasm.net" in submission_url.lower():
                audio_url = self.resolve_soundgasm(submission_url, lambda *_: None)
                if audio_url:
                    candidates.append((audio_url, ".m4a", "soundgasm resolved", "audio"))

        # The RSS thumbnail is only a real picture for image posts. For a video or an external page it is the
        # video's first frame / a link preview, so it is never used as a stand-in.
        if self._thumbnail_ok(submission_url, entry):
            thumb = self.extract_thumbnail_from_content(content_html)
            if thumb:
                orig_url, ext = thumb
                full_url = self.upgrade_to_source_resolution(orig_url)
                if full_url != orig_url:
                    candidates.append((full_url, ext, "RSS image upgraded to source resolution", "image"))
                # Only a genuine image host may stand in: preview/external-preview URLs are video stills.
                if (urllib.parse.urlparse(orig_url).hostname or "") in self.REAL_IMAGE_HOSTS:
                    candidates.append((orig_url, ext, "RSS image", "image"))
        return candidates

    @classmethod
    def too_small(cls, content):
        """True for a picture whose shorter side is under MIN_IMAGE_PX (or a tiny file when PIL is missing)."""
        try:
            from PIL import Image
            import io
            with Image.open(io.BytesIO(content)) as im:
                return min(im.size) < cls.MIN_IMAGE_PX
        except ImportError:
            return len(content) < 40000
        except Exception:
            return False

    def download_one(self, media_url, ext, clean_title, dest_dir, log, check_size=False):
        low = media_url.lower()
        if "redgifs" in low:
            referer = "https://www.redgifs.com/"
        elif "v.redd.it" in low:
            # v.redd.it rejects requests without a Referer (403).
            referer = "https://www.reddit.com/"
        else:
            referer = None
        try:
            content = self.http_get_bytes(media_url, referer=referer)
        except Exception as ex:
            log(f"   -> failed to fetch file: {str(ex)} [{media_url}]", "warning")
            return "fail", None

        if check_size and self.too_small(content):
            log(f"   -> too small to be a real image, skipped [{media_url}]", "warning")
            return "fail", None

        file_hash = hashlib.md5(content).hexdigest()
        if file_hash in self.seen_hashes:
            log("   -> duplicate content, skipped")
            return "dupe", None
        self.seen_hashes.add(file_hash)

        filename = f"{clean_title}_{file_hash[:8]}{ext}"
        dest_path = os.path.join(dest_dir, filename)
        if os.path.exists(dest_path):
            return "dupe", None
        try:
            with open(dest_path, "wb") as f:
                f.write(content)
            return "ok", dest_path
        except Exception as ex:
            log(f"   -> failed to save file: {str(ex)}", "warning")
            return "fail", None

    def try_mux_audio(self, video_url, video_path, log):
        m = re.search(r"v\.redd\.it/([A-Za-z0-9]+)/", video_url)
        if not m or video_path is None:
            return
        vid_id = m.group(1)

        audio_bytes = None
        for a_name in ("CMAF_AUDIO_128.mp4", "CMAF_AUDIO_64.mp4", "DASH_audio.mp3", "DASH_AUDIO_128.mp3", "DASH_audio_128.mp3"):
            try:
                audio_bytes = self.http_get_bytes(f"https://v.redd.it/{vid_id}/{a_name}",
                                                    referer="https://www.reddit.com/")
                if audio_bytes:
                    break
            except Exception:
                continue
        if not audio_bytes:
            return
        if not self.ffmpeg_available:
            if not self._ffmpeg_warned:
                log("   -> ffmpeg not found on PATH; install it to keep audio. "
                    "Video kept silent.", "warning")
                self._ffmpeg_warned = True
            return

        audio_path = video_path + ".audio.mp3"
        muxed_path = video_path + ".muxed.mp4"
        try:
            with open(audio_path, "wb") as f:
                f.write(audio_bytes)
            subprocess.run(
                ["ffmpeg", "-nostdin", "-y", "-i", video_path, "-i", audio_path,
                 "-c", "copy", "-map", "0:v:0", "-map", "1:a:0", "-shortest", muxed_path],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=True, **quiet())
            os.remove(video_path)
            os.rename(muxed_path, video_path)
            log("   -> audio muxed successfully")
        except Exception as ex:
            log(f"   -> audio mux failed ({ex}); video kept silent", "warning")
        finally:
            for p in (audio_path, muxed_path):
                if p != video_path and os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

    # ---------- plugin entrypoint ----------
    def fetch(self, query, limit, sort, time_range, dest_dir, log, progress, stop_event,
              early_preview_cb=None, randomize=False, prioritize_images=False,
              item_cb=None, skip_ids=None):
        sub = query.strip().replace("r/", "")
        self.rate_limiter.notify = log
        if getattr(self, "_site_check", False):
            self.rate_limiter.min_interval = 1.5          # a check makes only a handful of requests
        os.makedirs(dest_dir, exist_ok=True)
        log(f"Fetching r/{sub} ({sort}) from the Reddit archive...")
        entries = self.archive_entries(sub, sort or "New", time_range or "month", log, stop_event)
        if entries is None:
            log("The archive could not be reached; trying Reddit's own feed (Reddit ended it on 2026-11-13)...", "warning")
            rss_url = self.build_rss_url(sub, sort or "New", time_range or "month")
            xml_text = self.http_get(rss_url, log)
            if xml_text is None:
                log("Could not retrieve subreddit feed. Aborting.", "error")
                return []
            entries = self.parse_feed(xml_text, log)
        if not entries:
            log("No posts found (or the subreddit is private, banned or has no pictures).", "error")
            return []
        if randomize:
            random.shuffle(entries)

        log(f"Found {len(entries)} posts. Resolving media "
            "...")
        results = []
        images_kept = 0
        videos_kept = 0
        total = len(entries)
        for idx, entry in enumerate(entries, start=1):
            if stop_event.is_set():
                log("--- Stopped by user ---", "warning")
                break
            progress(idx, total, "Scanning posts")
            if len(results) >= limit:
                break

            title = entry["title"]
            clean_title = re.sub(r'[\\/*?:"<>|]', "", title)[:40].strip()
            post_id_match = re.search(r"/comments/([a-z0-9]+)/", entry.get("link", ""), re.IGNORECASE)
            post_id = post_id_match.group(1).lower() if post_id_match else ""
            if skip_ids and post_id and post_id in skip_ids:
                continue  # already collected by an earlier request

            candidates = self.build_candidates(entry)
            # A gifv/redgifs/v.redd.it post's later candidates are often
            # Skip the whole post, not just the video: its thumbnail fallback gave blurry "images".
            is_video_post = bool(candidates) and candidates[0][3] == "video"
            wanted = getattr(self, "wanted_types", None)
            if wanted and candidates and (("video" if is_video_post else "image") not in wanted):
                log(f"[{idx}/{total}] skipped ({'video' if is_video_post else 'image'} not selected): {clean_title}")
                continue
            if is_video_post:
                # never fall back to the post's thumbnail: it is just the video's first frame
                candidates = [c for c in candidates if c[3] != "image"]
            if getattr(self, "_site_check", False) and is_video_post:
                continue                    # a check wants a quick image, not a video
            if prioritize_images and is_video_post and videos_kept * 4 >= images_kept:
                log(f"[{idx}/{total}] skipped (prioritizing images): {clean_title}")
                continue

            gallery = []
            if post_id and "/gallery/" in (self.extract_submission_link(entry.get("content_html", "")) or ""):
                gallery = self.resolve_gallery(post_id, log)
            if gallery:
                got = 0
                for g_url, g_ext in gallery:
                    if stop_event.is_set() or len(results) >= limit:
                        break
                    res, path = self.download_one(g_url, g_ext, clean_title, dest_dir, log, check_size=True)
                    if res == "ok":
                        got += 1
                        images_kept += 1
                        results.append(MediaItem(
                            file_path=path, caption=title, media_type="image",
                            source_label=f"r/{sub} via Reddit RSS", post_id=post_id,
                            source_type="reddit"))
                        if item_cb is not None:
                            item_cb(results[-1])
                        if early_preview_cb is not None and len(results) == 3:
                            early_preview_cb(list(results))
                            early_preview_cb = None
                log(f"[{idx}/{total}] album: {got} of {len(gallery)} photo(s): {clean_title}")
                continue

            result, dest_path, media_type = "fail", None, "image"
            for url, ext, cand_label, cand_type in candidates:
                if stop_event.is_set():
                    break
                result, dest_path = self.download_one(url, ext, clean_title, dest_dir, log,
                                                          check_size=(cand_type == "image"))
                if result in ("ok", "dupe"):
                    media_type = cand_type
                    if result == "ok" and cand_label.startswith("v.redd.it DASH_"):
                        self.try_mux_audio(url, dest_path, log)
                    break

            if result == "ok":
                if media_type == "video":
                    videos_kept += 1
                else:
                    images_kept += 1
                log(f"[{idx}/{total}] downloaded: {clean_title}")
                results.append(MediaItem(
                    file_path=dest_path, caption=title, media_type=media_type,
                    source_label=f"r/{sub} via Reddit RSS", post_id=post_id,
                    source_type="reddit"))
                if item_cb is not None:
                    item_cb(results[-1])
                if early_preview_cb is not None and len(results) == 3:
                    early_preview_cb(list(results))
                    early_preview_cb = None  # fire exactly once
            elif result == "dupe":
                pass
            else:
                log(f"[{idx}/{total}] no usable media: {clean_title}")

        progress(total, total, "Done")
        log(f"--- r/{sub}: {len(results)} item(s) collected ---")
        return results
