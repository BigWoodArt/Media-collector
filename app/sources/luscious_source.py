"""Luscious albums, through the site's own GraphQL service (no login).

Query forms: search words (albums that match, a few pictures from each) | an album address | album:<number>.
The album request shape for pictures was first worked out by PerStrateg in the DefeatAds extension."""
import json
import re
import urllib.request

from core.safety import is_blocked
from sources.json_board import JsonBoardSource, ApiError

API = "https://members.luscious.net/graphql/nobatch/?operationName="
HOST = "https://members.luscious.net"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"),
    "Accept": "application/json", "Content-Type": "application/json", "Origin": HOST, "Referer": HOST + "/",
}
PER_ALBUM = 10          # a word search takes this many from each album, so one big album does not fill the run

PICTURES = ("query AlbumListOwnPictures($input: PictureListInput!) { picture { list(input: $input) { "
            "info { total_pages } items { id title is_animated url_to_original url_to_video tags { text } "
            "thumbnails { size width height url } } } } }")
SEARCH = ("query AlbumList($input: AlbumListInput!) { album { list(input: $input) { info { total_pages } "
          "items { id title number_of_pictures tags { text } genres { title } audiences { title } "
          "content { title } } } } }")
ALBUM = ("query AlbumGet($id: ID!) { album { get(id: $id) { ... on Album { id title tags { text } "
         "genres { title } audiences { title } content { title } } } } }")

ALBUM_URL_RE = re.compile(r"(?:^album:|luscious\.net/albums/[^/?#]*?_)(\d+)", re.I)


def album_id(query):
    """The album number in an album address or 'album:123'; '' for ordinary search words."""
    m = ALBUM_URL_RE.search((query or "").strip())
    return m.group(1) if m else ""


def album_words(album):
    """Everything an album says about itself, for the content guard."""
    album = album or {}
    words = [album.get("title")]
    words += [t.get("text") for t in album.get("tags") or []]
    for key in ("genres", "audiences"):
        words += [g.get("title") for g in album.get(key) or []]
    content = album.get("content")
    words.append(content.get("title") if isinstance(content, dict) else None)
    return " ".join(str(w) for w in words if w)


def picture_url(item):
    """The best file of one picture: the video for an animation, else the original, else the largest rendition."""
    if item.get("is_animated") and item.get("url_to_video"):
        return item["url_to_video"]
    if item.get("url_to_original"):
        return item["url_to_original"]
    thumbs = [t for t in item.get("thumbnails") or [] if t.get("url")]
    for t in thumbs:
        if t.get("size") == "xMax":
            return t["url"]
    thumbs.sort(key=lambda t: -(t.get("width") or 0) * (t.get("height") or 0))
    return thumbs[0]["url"] if thumbs else ""


class LusciousSource(JsonBoardSource):
    id, label = "luscious", "Luscious"
    category = "Gallery sites"
    prefix = "lus_"
    base_url = HOST
    default_limit = 30
    min_interval = 1.5
    order_choices = [("trending", "Trending", {"sort": "date_trending"}), ("new", "Newest", {"sort": "date_newest"}),
                     ("top", "Top rated", {"sort": "rating_all_time"}), ("match", "Best match", {"sort": "search_score"})]
    default_order = "trending"
    min_score_choices = []
    check_query = "latex"
    query_hint = "words, or an album address"
    order_help = ("Words search albums and take up to 10 pictures from each, in this order. "
                  "An album address takes that album.")

    @staticmethod
    def _post(operation, query, variables, timeout=20):
        req = urllib.request.Request(API + operation, headers=HEADERS, data=json.dumps(
            {"operationName": operation, "query": query, "variables": variables}).encode("utf-8"))
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        try:
            data = json.loads(raw)
        except ValueError:
            raise ApiError("got a web page instead of data (browser check or block)")
        if data.get("errors"):
            raise ApiError(str(data["errors"][0].get("message") or "the site reported an error")[:160])
        return data.get("data") or {}

    def _ask(self, operation, query, variables):
        self._wait()
        return self._post(operation, query, variables)

    def _pictures(self, aid, page):
        """-> (posts, total_pages) of one page of an album."""
        data = self._ask("AlbumListOwnPictures", PICTURES,
                         {"input": {"filters": [{"name": "album_id", "value": str(aid)}], "page": page}})
        listing = (data.get("picture") or {}).get("list") or {}
        posts = []
        for item in listing.get("items") or []:
            url = picture_url(item)
            if url:
                tags = [t.get("text") for t in item.get("tags") or [] if t.get("text")]
                # "text" is read word by word by the content guard, so tags of several words are caught too
                posts.append({"id": item.get("id"), "url": url, "tags": tags,
                              "text": " ".join([item.get("title") or ""] + tags)})
        return posts, int((listing.get("info") or {}).get("total_pages") or 0)

    def _search(self, words, page):
        """-> (albums, total_pages); albums the content guard rejects are left out."""
        data = self._ask("AlbumList", SEARCH, {"input": {
            "display": self._sort or "date_trending", "page": page,
            "filters": [{"name": "search_query", "value": words}]}})
        listing = (data.get("album") or {}).get("list") or {}
        albums = [a for a in listing.get("items") or [] if a.get("id") and not is_blocked(album_words(a))]
        return albums, int((listing.get("info") or {}).get("total_pages") or 0)

    def _page(self, query, cursor):
        aid = album_id(query)
        if aid:
            return self._album_page(aid, cursor)
        state = cursor or {"queue": [], "next": 1, "pages": 1}
        while True:
            if not state["queue"]:
                if state["next"] > state["pages"]:
                    return [], None
                state["queue"], state["pages"] = self._search(query, state["next"])
                state["next"] += 1
                if not state["queue"]:
                    continue
            album = state["queue"].pop(0)
            posts = self._pictures(album["id"], 1)[0][:PER_ALBUM]
            for p in posts:
                p["title"] = album.get("title") or ""
            if posts:
                more = state["queue"] or state["next"] <= state["pages"]
                return posts, state if more else None

    def _album_page(self, aid, cursor):
        if cursor is None:
            album = (self._ask("AlbumGet", ALBUM, {"id": aid}).get("album") or {}).get("get") or {}
            if not album.get("id"):
                raise ApiError(f"album {aid} was not found")
            if is_blocked(album_words(album)):
                raise ApiError("that album is tagged with material this tool never collects")
            cursor = (1, album.get("title") or "")
        page, title = cursor
        posts, pages = self._pictures(aid, page)
        for p in posts:
            p["title"] = title
        return posts, (page + 1, title) if page < pages else None

    def _download_headers(self):
        return {"User-Agent": HEADERS["User-Agent"], "Referer": HOST + "/"}

    @classmethod
    def suggest(cls, query):
        q = (query or "").strip()
        if not q or album_id(q):
            return []
        try:
            data = cls._post("AlbumList", SEARCH, {"input": {
                "display": "date_trending", "page": 1, "filters": [{"name": "search_query", "value": q}]}}, timeout=8)
            items = data["album"]["list"]["items"]
        except Exception:
            return []
        out = [{"value": f"album:{a['id']}", "label": f"Luscious album: {a.get('title') or a['id']}",
                "count": a.get("number_of_pictures"), "nofilter": True}
               for a in items if a.get("id") and not is_blocked(album_words(a))][:8]
        if out:
            out.insert(0, {"value": q, "label": f"Luscious {q}", "count": None, "nofilter": True})
        return out
