"""Headless collection engine: a Collection (folder + memory of what was fetched/rejected) and a Job that runs
a list of Picks (site + search value) in one worker thread and reports through an event queue.
No UI imports, so it is fully testable."""
import hashlib
import json
import os
import queue
import tempfile
import threading
import time
import traceback
import zipfile
from dataclasses import dataclass, field

from core import netlog
from core.thumbs import looks_like_error_page, make_thumb
from core.util import safe_name

from concurrent.futures import ThreadPoolExecutor, wait

netlog.install()      # log every HTTP call, retry transient errors, make downloads stoppable/skippable
from sources import SOURCE_BY_ID, SOURCE_CLASSES
from sources.base import Source

MANIFEST = "collection.json"


def add_tokens(query, suffix):
    """Append each suffix token (sort:score, score:>=10) unless the query already has one of that kind."""
    have = query.split()
    for token in (suffix or "").split():
        kind = token.split(":", 1)[0] + ":"
        if not any(t.lstrip("-").startswith(kind) for t in have):
            query += " " + token
    return query


@dataclass
class Pick:
    source_id: str
    value: str          # exactly what is typed into that site's search (tag, subreddit, creator, ...)
    label: str = ""     # display text
    order: str = ""     # the site's own sort choice key ("" = site default)
    min_score: str = ""  # boorus: minimum-score choice key ("" = none)
    limit: int = 0      # items to fetch; 0 = the job's default
    types: str = ""     # comma list of image,video,audio; "" = the job's default
    randomize: bool = False
    prioritize: bool = False
    status: str = ""    # last result: done / empty / failed / stopped ("" = never run)
    kept: int = 0       # items kept in the last run

    def key(self):
        # the same search word may be queued more than once with different Order / Min score (Reddit New and Top)
        return (self.source_id, self.value.strip().lower(), self.order, self.min_score)

    def type_set(self):
        return {t for t in self.types.split(",") if t}

    def to_dict(self):
        return {"source": self.source_id, "value": self.value, "label": self.label, "order": self.order,
                "min_score": self.min_score, "limit": self.limit, "types": self.types,
                "randomize": self.randomize, "prioritize": self.prioritize,
                "status": self.status, "kept": self.kept}

    @classmethod
    def from_dict(cls, d):
        try:
            return cls(str(d["source"]), str(d["value"]), str(d.get("label", "")), str(d.get("order", "")),
                       str(d.get("min_score", "")), int(d.get("limit", 0) or 0), str(d.get("types", "")),
                       bool(d.get("randomize")), bool(d.get("prioritize")), str(d.get("status", "")),
                       int(d.get("kept", 0) or 0))
        except (KeyError, TypeError, ValueError):
            return None


@dataclass
class Options:
    limit: int = 50
    types: set = field(default_factory=lambda: {"image", "video"})   # used when a pick has no types of its own
    max_mb: int = 0                             # skip downloads larger than this (0 = no limit)
    parallel: int = 1                           # sites searched at the same time (one site's searches stay in order)


class Collection:
    """A themed folder. collection.json remembers every post id ever fetched so repeat runs add new items."""

    def __init__(self, root, name):
        self.name = name
        self.dir = os.path.join(root, safe_name(name, "collection"))
        self.seen = set()
        self.rejected = set()
        self.rejected_hashes = set()   # content you deleted with the X: never re-downloaded from another site
        self.picks = []          # saved searches (list of Pick), so a collection reopens as you left it
        self.hash_cache = {}     # relative path -> [size, mtime, md5], so unchanged files are never re-hashed
        self._by_hash = {}       # md5 -> path of the first copy (duplicate check across all sources)
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._load()

    def _path(self):
        return os.path.join(self.dir, MANIFEST)

    def _load(self):
        try:
            with open(self._path(), "r", encoding="utf-8") as f:
                data = json.load(f)
            self.seen = set(data.get("seen", []))
            self.rejected = set(data.get("rejected", []))
            self.rejected_hashes = set(data.get("rejected_hashes", []))
            self.picks = [p for p in (Pick.from_dict(d) for d in data.get("picks", [])) if p]
            self.hash_cache = {k: v for k, v in (data.get("hashes") or {}).items()
                               if isinstance(v, list) and len(v) == 3}
        except (OSError, ValueError, AttributeError, TypeError):
            pass

    def save(self):
        os.makedirs(self.dir, exist_ok=True)
        with self._lock:
            payload = {"seen": sorted(self.seen), "rejected": sorted(self.rejected),
                       "rejected_hashes": sorted(self.rejected_hashes),
                       "picks": [p.to_dict() for p in self.picks], "hashes": dict(self.hash_cache)}
        with self._save_lock:                   # searches finishing together must not share the temp file
            tmp = self._path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            os.replace(tmp, self._path())

    def mark_seen(self, post_id):
        with self._lock:
            self.seen.add(post_id)

    def reject(self, post_id, file_path):
        """Delete the file and never fetch that post again."""
        try:
            self.rejected_hashes.add(file_md5(file_path))
        except OSError:
            pass
        with self._lock:
            self.seen.add(post_id)
            self.rejected.add(post_id)
        try:
            os.remove(file_path)
        except OSError:
            pass

    def index_hashes(self, stop=None):
        """Hash every media file already in the collection (cached by size+mtime) so a new download that is
        byte-identical to ANY earlier file, from any site, can be recognised. Returns (files, newly_hashed)."""
        found, cache, fresh = {}, {}, 0
        for base, dirs, files in os.walk(self.dir):
            dirs[:] = [d for d in dirs if d != STAGING]
            for fn in files:
                if fn == MANIFEST or fn.endswith(".tmp"):
                    continue
                if stop is not None and stop.is_set():
                    break
                full = os.path.join(base, fn)
                rel = os.path.relpath(full, self.dir)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                if st.st_size == 0:
                    continue
                c = self.hash_cache.get(rel)
                if not c or c[0] != st.st_size or abs(c[1] - st.st_mtime) > 1:
                    try:
                        c = [st.st_size, st.st_mtime, file_md5(full)]
                    except OSError:
                        continue
                    fresh += 1
                cache[rel] = c
                found.setdefault(c[2], full)
        with self._lock:
            self.hash_cache, self._by_hash = cache, found
        return len(cache), fresh

    def duplicate_of(self, path):
        """Path of an earlier byte-identical file, or None (and remember this one)."""
        try:
            st = os.stat(path)
            if st.st_size == 0:
                return None
            h = file_md5(path)
        except OSError:
            return None
        with self._lock:
            if h in self.rejected_hashes:
                return "(a file you deleted earlier)"
            other = self._by_hash.get(h)
            if other and other != path and os.path.exists(other):
                return other
            self._by_hash[h] = path
            self.hash_cache[os.path.relpath(path, self.dir)] = [st.st_size, st.st_mtime, h]
        return None

    def skip_ids(self):
        with self._lock:
            return set(self.seen)

    def export_zip(self, dest_zip):
        """Zip the collection's media (not its bookkeeping file). Returns the file count."""
        n = 0
        with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_STORED) as z:
            for base, dirs, files in os.walk(self.dir):
                dirs[:] = [d for d in dirs if d != STAGING]
                for fn in files:
                    if fn == MANIFEST or fn.endswith(".tmp"):
                        continue
                    full = os.path.join(base, fn)
                    z.write(full, os.path.relpath(full, self.dir))
                    n += 1
        return n


def file_md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class _Ctx:
    """Skip flags of one running search."""
    def __init__(self):
        self.skip_event = threading.Event()
        self.pick_skip = threading.Event()


class CombinedStop:
    """is_set() when either event is set (the job's stop button, or a per-pick cancel)."""
    def __init__(self, *events):
        self.events = events

    def is_set(self):
        return any(e.is_set() for e in self.events)

    def wait(self, timeout=None):
        return self.is_set()


class Job:
    """Runs picks one after another (keeps each site's rate limit) off the UI thread.
    Events on self.events: ("log", msg, level) ("progress", cur, total, prefix) ("item", pick, item, thumb)
    ("pick_done", pick, count, status, detail) ("done", total, stopped)."""

    def __init__(self, collection, picks, options, credentials=None):
        self.collection, self.picks, self.options = collection, list(picks), options
        self.credentials = credentials or {}
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.thread = None
        self.total = 0
        self._active = []                       # per-search state of the searches running right now
        self._lock = threading.Lock()           # guards _active, total and the keep/duplicate decision
        self._seq = 0

    def skip_source(self):
        """Give up on the running search(es) (what they already kept stays) and move on to the next one."""
        with self._lock:
            for c in self._active:
                c.pick_skip.set()
                c.skip_event.set()              # also abandon the file in flight

    def skip_current(self):
        """Abandon the file(s) being downloaded right now and carry on with the next one."""
        with self._lock:
            for c in self._active:
                c.skip_event.set()

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def _emit(self, *event):
        self.events.put(event)

    def _run(self):
        try:
            try:
                n, fresh = self.collection.index_hashes(self.stop_event)
                self._emit("log", f"duplicate check: {n} existing file(s) indexed ({fresh} newly hashed)", "debug")
            except Exception as ex:
                self._emit("log", f"duplicate indexing failed: {type(ex).__name__}: {ex}", "warning")
            # One queue per site, in the order the sites first appear: a site's searches stay in order (its rate
            # limit is respected) while different sites run side by side.
            groups = {}
            for pick in self.picks:
                groups.setdefault(pick.source_id, []).append(pick)
            pending = queue.Queue()
            for g in groups.values():
                pending.put(g)

            def worker():
                while not self.stop_event.is_set():
                    try:
                        group = pending.get_nowait()
                    except queue.Empty:
                        return
                    for pick in group:
                        if self.stop_event.is_set():
                            break
                        try:
                            self._run_pick(pick)
                        except Exception as ex:             # one broken search must not take the worker down
                            self._emit("log", f"[{pick.source_id}: {pick.value}] CRITICAL: {type(ex).__name__}: {ex}\n"
                                              f"{traceback.format_exc()}", "error")
                            self._emit("pick_done", pick, 0, "failed", f"{type(ex).__name__}: {ex}")

            n = max(1, min(int(self.options.parallel or 1), len(groups) or 1))
            if n == 1:
                worker()
            else:
                self._emit("log", f"running {len(groups)} site(s), {n} at a time", "debug")
                threads = [threading.Thread(target=worker, daemon=True) for _ in range(n)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
        finally:
            self._emit("dl", 0, 0, 0.0, "")
            try:
                os.rmdir(os.path.join(self.collection.dir, STAGING))
            except OSError:
                pass
            try:
                self.collection.save()
            except OSError as ex:
                self._emit("log", f"Couldn't save collection memory: {ex}", "error")
            self._emit("done", self.total, self.stop_event.is_set())

    def _run_pick(self, pick):
        cls = SOURCE_BY_ID.get(pick.source_id)
        label = f"{cls.label if cls else pick.source_id}: {pick.value}"
        if cls is None:
            self._emit("pick_done", pick, 0, "failed", "unknown site")
            return
        opts = self.options
        ctx = _Ctx()                     # Skip buttons act on the searches running now, never on a later one
        with self._lock:
            self._active.append(ctx)
            self._seq += 1
            seq = self._seq
        netlog.set_control(netlog.DownloadControl(
            self.stop_event, ctx.skip_event, max(0, int(opts.max_mb or 0)) * 1048576,
            lambda done, total, bps, url: self._emit("dl", done, total, bps, url)))
        try:
            self._run_pick_inner(pick, cls, label, opts, ctx, seq)
        finally:
            netlog.clear_control()
            with self._lock:
                self._active.remove(ctx)

    def _run_pick_inner(self, pick, cls, label, opts, ctx, seq):
        limit = pick.limit or opts.limit or cls.default_limit
        types = pick.type_set() or opts.types
        resolved = cls.resolve(pick.order, pick.min_score)
        sort, time_range = resolved.get("sort"), resolved.get("time_range")
        query = add_tokens(pick.value, resolved.get("query_suffix", ""))
        # One flat folder per collection (every site, every search). Sources save into a private staging folder;
        # each kept file is then moved up with a unique name, so two sites' same-named files can't overwrite.
        dest = os.path.join(self.collection.dir, STAGING, str(seq))     # private per search (searches run side by side)
        os.makedirs(dest, exist_ok=True)
        creds = self.credentials.get(pick.source_id) or {}
        self._emit("log", f"[{label}] START order={pick.order or cls.default_order!r} min_score={pick.min_score!r} limit={limit} -> "
                          f"query={query!r} sort={sort} time={time_range} shuffle={pick.randomize} "
                          f"prioritize={pick.prioritize} types={sorted(types)} "
                          f"credentials_set={sorted(creds)} dest={dest}", "debug")
        try:
            source = cls(**creds) if creds else cls()
        except TypeError as ex:
            self._emit("pick_done", pick, 0, "failed", f"bad settings for this site: {ex}")
            return

        source.wanted_types = set(types)        # sources that can, skip unwanted types BEFORE downloading
        errors, kept, skipped = [], [], {"error_page": 0, "type": 0, "duplicate": 0}

        def log_cb(msg, level="info"):
            if level == "error" and any(t in msg for t in ("Skipped by user", "Stopped by user", "Skipped: larger")):
                level = "warning"                       # your own choice, not a site failure
            if level == "error":
                errors.append(msg)
            self._emit("log", f"[{label}] {msg}", level)

        def progress_cb(cur, total, prefix):
            self._emit("progress", cur, total, f"{prefix}: {label}")

        def item_cb(item):
            if looks_like_error_page(item.file_path):
                skipped["error_page"] += 1
                log_cb(f"discarded {os.path.basename(item.file_path)}: an error page, not a real file", "warning")
                _rm(item.file_path)
                return
            if item.media_type not in types:
                skipped["type"] += 1
                self._emit("log", f"[{label}] dropped {item.post_id} ({item.media_type} not selected)", "debug")
                _rm(item.file_path)
                self.collection.mark_seen(item.post_id)     # don't re-download a type you excluded
                return
            with self._lock:            # settle + duplicate check as one step, so two sites can't both keep one file
                item.file_path = _settle(item.file_path, self.collection.dir, cls.id)
                twin = self.collection.duplicate_of(item.file_path)
                if twin:
                    skipped["duplicate"] += 1
                    self.collection.mark_seen(item.post_id)
                    self._emit("log", f"[{label}] duplicate {item.post_id}: identical to {os.path.relpath(twin, self.collection.dir) if os.path.isabs(twin) else twin}"
                                      " - removed", "info")
                    _rm(item.file_path)
                    return
                self.collection.mark_seen(item.post_id)
                kept.append(item)
                self.total += 1
            self._emit("log", f"[{label}] kept {item.post_id} {item.media_type} "
                              f"{os.path.getsize(item.file_path)} bytes -> {item.file_path}", "debug")
            self._emit("item", pick, item, make_thumb(item.file_path, item.media_type))

        http = []
        netlog.begin(http)
        status, detail = "done", ""
        started = time.time()
        try:
            source.fetch(query, limit, sort, time_range, dest, log_cb, progress_cb,
                         CombinedStop(self.stop_event, ctx.pick_skip), None, pick.randomize, pick.prioritize,
                         item_cb=item_cb, skip_ids=self.collection.skip_ids())
        except Exception as ex:                     # a broken site must not stop the other picks
            status, detail = "failed", f"{type(ex).__name__}: {ex}"
            self._emit("log", f"[{label}] CRITICAL: {detail}\n{traceback.format_exc()}", "error")
        finally:
            netlog.end()
        for h in http:
            line = f"HTTP {h.get('status')} {h.get('ms')}ms {h.get('url')}"
            if h.get("retry"):
                line += f" (retry {h['retry']})"
            if h.get("error"):
                line += f" ERROR {h['error']}"
            if h.get("body") and (h.get("status") not in (200, 206) or h.get("error")):
                line += f" body={h['body'][:200]!r}"
            self._emit("log", f"[{label}] {line}", "debug")
        if ctx.pick_skip.is_set() and not self.stop_event.is_set():
            status, detail = "stopped", "skipped by you"
        elif status == "done":
            if self.stop_event.is_set() and len(kept) < limit:
                status = "stopped"
            elif not kept and errors:
                status, detail = "failed", errors[-1]
            elif not kept:
                status = "empty"
                detail = (f"{skipped['duplicate']} duplicate(s) of files you already have"
                          if skipped["duplicate"] else "nothing new matched")
        self._emit("log", f"[{label}] END status={status} kept={len(kept)} skipped={skipped} "
                          f"http_calls={len(http)} seconds={time.time() - started:.1f}", "debug")
        try:
            for fn in os.listdir(dest):
                if fn.endswith(".tmp") or not os.path.isdir(os.path.join(dest, fn)):
                    _rm(os.path.join(dest, fn))         # leftovers of failed or discarded downloads
            os.rmdir(dest)
        except OSError:
            pass
        pick.status, pick.kept = status, len(kept)
        self.collection.save()
        self._emit("pick_done", pick, len(kept), status, detail)


STAGING = ".incoming"


def _settle(path, folder, prefix=""):
    """Move a freshly downloaded file from staging into the collection folder (never overwriting).
    The site id is put in front of the name (xyz.jpg -> reddit_xyz.jpg) so a file's source is obvious."""
    if not path or not os.path.isfile(path):
        return path
    name = os.path.basename(path)
    if prefix and not name.lower().startswith(prefix.lower() + "_"):
        name = f"{prefix}_{name}"
    base, ext = os.path.splitext(name)
    target, n = os.path.join(folder, name), 1
    while os.path.exists(target):
        n += 1
        target = os.path.join(folder, f"{base}_{n}{ext}")
    try:
        os.replace(path, target)
    except OSError:
        return path
    return target


def _rm(path):
    try:
        os.remove(path)
    except OSError:
        pass


def has_lookup(cls):
    """True if the site has its own Find lookup (suggest)."""
    return cls.suggest.__func__ is not Source.suggest.__func__


def suggest_all(query, source_ids=None, timeout=15.0, min_count=0, per_site=5, report=None):
    """Ask every site that supports it for real matches. Returns the most popular first across ALL sites:
    [{"source": id, "site": label, "value", "label", "count"}]. Matches with a known size under min_count are
    dropped; matches with no known size go last. Each site keeps its best per_site matches. A slow or broken
    site just contributes nothing."""
    ids = source_ids or list(SOURCE_BY_ID)
    results, lock = [], threading.Lock()

    def one(sid):
        cls = SOURCE_BY_ID[sid]
        t0 = time.time()
        try:
            found = cls.suggest(query) or []
        except Exception:
            found = []
        if report and has_lookup(cls):                  # only sites that have a lookup
            report(cls.label, len(found), round(time.time() - t0, 1))
        with lock:
            for m in found:
                label = m.get("label") or str(m["value"])
                tag = label[len(cls.label):].strip() if label.lower().startswith(cls.label.lower()) else label
                results.append({"source": sid, "site": cls.label, "value": m["value"],
                                "label": label, "tag": tag or label, "count": m.get("count"), "approx": m.get("approx") or "",
                                "nofilter": bool(m.get("nofilter"))})

    threads = [threading.Thread(target=one, args=(sid,), daemon=True) for sid in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout)
    seen, out = set(), []
    for r in results:
        key = (r["source"], str(r["value"]).lower())
        if key in seen:
            continue
        seen.add(key)
        if r["count"] is not None and r["count"] < min_count and not r["nofilter"]:
            continue
        out.append(r)
    names = {query.strip().lower().lstrip("#"), query.strip().lower().replace(" ", ""),
             query.strip().lower().replace(" ", "_")}
    out.sort(key=lambda r: (str(r["value"]).lower() not in names, r["count"] is None, -(r["count"] or 0)))
    kept, taken = [], {}
    for r in out:
        if taken.get(r["source"], 0) < per_site:
            kept.append(r)
            taken[r["source"]] = taken.get(r["source"], 0) + 1
    return kept


SAMPLE_MAX_BYTES = 30 * 1024 * 1024
SAMPLE_SECONDS = 20.0


def _fetch_sample_image(source, item, dest_dir, stop_event):
    """Site check normally only probes a media URL. For an IMAGE result, really download it (up to 30 MB) so the
    results window can show it. Returns the saved path or raises. Videos stay placeholders."""
    import urllib.request
    from urllib.parse import urlparse
    url = item.extra.get("probe_url") or item.extra.get("original_url") or ""
    if not url:
        raise ValueError("no media URL to fetch")
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"):
        ext = ".jpg"
    path = os.path.join(dest_dir, "sample" + ext)
    if hasattr(source, "_get_media"):               # Kemono/Coomer: knows its file servers and preview fallback
        data, _ = source._get_media(url, item.attribution or source.root + "/")
    else:
        headers = {}
        if hasattr(source, "_download_headers"):
            try:
                headers = dict(source._download_headers())
            except Exception:
                headers = {}
        origin = f"{urlparse(url).scheme}://{urlparse(url).netloc}/"
        headers.setdefault("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                          "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36")
        headers.setdefault("Referer", item.attribution or getattr(source, "base_url", "") or origin)
        headers.pop("Range", None)
        end, chunks, total = time.time() + SAMPLE_SECONDS, [], 0
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as resp:
            while True:
                if stop_event.is_set() or time.time() > end:
                    raise TimeoutError("sample download cut off")
                chunk = resp.read(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > SAMPLE_MAX_BYTES:
                    raise ValueError("image over 30 MB - shown as a placeholder")
        data = b"".join(chunks)
    if not data or looks_like_error_page_bytes(data):
        raise ValueError("the server sent a web page, not an image")
    with open(path, "wb") as f:
        f.write(data)
    return path


def looks_like_error_page_bytes(data):
    return data[:16].lstrip().lower().startswith((b"<!doctype", b"<html", b"<head", b"<body", b"<?xml", b"{", b"["))


def check_sites(credentials=None, on_result=None, stop_event=None, workers=10):
    """One tiny harmless search (limit 1) per site: which sources answer right now?
    Returns (results, temp_dir). Each result: {"id","label","result": ok|empty|fail|stopped, "elapsed",
    "detail","http","item","thumb"}. on_result(result) is called from worker threads as each site finishes."""
    credentials = credentials or {}
    stop_event = stop_event or threading.Event()
    root = tempfile.mkdtemp(prefix="mc_sitecheck_")
    results = []
    live = {}               # site id -> (http list, messages list, start time): lets a timed-out site still report

    def one(cls):
        res = {"id": cls.id, "label": cls.label, "query": cls.check_query, "result": "fail", "elapsed": 0.0,
               "detail": "", "http": [], "item": None, "thumb": None}
        if stop_event.is_set():
            res["result"] = "stopped"
            return res
        dest = os.path.join(root, safe_name(cls.id))
        os.makedirs(dest, exist_ok=True)
        creds = credentials.get(cls.id) or {}
        messages, items, http = [], [], []
        started = time.time()
        live[cls.id] = (http, messages, started)
        site_timeout = threading.Event()
        timer = threading.Timer(float(getattr(cls, "check_timeout", 12.0)), site_timeout.set)   # cut a stuck site
        timer.daemon = True
        timer.start()
        netlog.begin(http)
        netlog.set_site_check(True, site_timeout)
        try:
            source = cls(**creds) if creds else cls()
            # Site check: sources probe the first media URL instead of downloading it.
            source._site_check = True
            resolved = cls.resolve("", "")
            fetched = source.fetch(add_tokens(cls.check_query, resolved.get("query_suffix", "")), 1,
                         resolved.get("sort"), resolved.get("time_range"), dest,
                         lambda m, lvl="info": messages.append((lvl, str(m))),
                         lambda *a: None, CombinedStop(stop_event, site_timeout), None, False, False,
                         item_cb=items.append, skip_ids=set())
            # A few older site-check branches return their probe item without
            # calling item_cb. Keep the checker compatible with both styles.
            if not items and fetched:
                items.extend(fetched)
        except Exception as ex:
            res["detail"] = f"{type(ex).__name__}: {ex}"
        finally:
            timer.cancel()
            site_timeout.set()
            netlog.clear_site_check()
            netlog.end()
        res["elapsed"], res["http"] = round(time.time() - started, 1), http
        res["messages"] = [f"{lvl}: {m}" for lvl, m in messages]
        good = [i for i in items if i.extra.get("site_check") or not looks_like_error_page(i.file_path)]
        if good:
            res["result"], res["item"] = "ok", good[0]
            it = good[0]
            if it.media_type == "image" and not (it.file_path and os.path.exists(it.file_path)) \
                    and not stop_event.is_set():
                try:
                    it.file_path = _fetch_sample_image(source, it, dest, stop_event)
                except Exception as ex:
                    res["messages"].append(f"info: sample image not shown: {type(ex).__name__}: {ex}")
            if good[0].file_path:
                res["thumb"] = make_thumb(good[0].file_path, good[0].media_type)
        elif stop_event.is_set():
            res["result"] = "stopped"
        elif res["detail"] or messages:
            # Preserve the source's own explanation in Site Check Results.
            # Prefer an error, otherwise the last warning/info emitted.
            errs = [m for lvl, m in messages if lvl == "error"]
            # An error wins; otherwise show the last few messages (the final "0 item(s) collected" line alone
            # hides why: guard skips, probe failures, empty pages).
            res["detail"] = res["detail"] or (errs[-1] if errs else " | ".join(m for _, m in messages[-3:]))
        else:
            res["result"], res["detail"] = "empty", "answered, but nothing matched"
        return res

    def wrapped(cls):
        r = one(cls)
        return cls, r

    ex = ThreadPoolExecutor(max_workers=workers)
    futures = {ex.submit(wrapped, cls): cls for cls in SOURCE_CLASSES}
    pending = set(futures)
    # Per-site time limit for a site check.
    limits = {c.id: float(getattr(c, "check_timeout", 12.0)) for c in SOURCE_CLASSES}
    deadline = time.time() + (max(limits.values(), default=12.0) + SAMPLE_SECONDS) * max(1, (len(SOURCE_CLASSES) + workers - 1) // workers)
    try:
        while pending and time.time() < deadline:
            done, pending = wait(pending, timeout=0.25)
            for fut in done:
                cls = futures[fut]
                try:
                    _, r = fut.result()
                except Exception as ex2:
                    r = {"id": cls.id, "label": cls.label, "query": cls.check_query,
                         "result": "fail", "elapsed": 0.0, "detail": f"{type(ex2).__name__}: {ex2}",
                         "http": [], "item": None, "thumb": None}
                results.append(r)
                if on_result:
                    try:
                        on_result(r)
                    except Exception:
                        pass
        # Anything still running gets a clean per-source stop signal.
        for fut in pending:
            cls = futures[fut]
            http, msgs, t0 = live.get(cls.id, ([], [], time.time()))
            r = {"id": cls.id, "label": cls.label, "query": cls.check_query,
                 "result": "stopped", "elapsed": round(time.time() - t0, 1),
                 "detail": f"site check exceeded the {limits.get(cls.id, 12.0):.0f}-second limit"
                           + (f" (last: {msgs[-1][1]})" if msgs else ""),
                 "http": list(http), "messages": [f"{l}: {m}" for l, m in msgs], "item": None, "thumb": None}
            results.append(r)
            if on_result:
                try:
                    on_result(r)
                except Exception:
                    pass
            fut.cancel()
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    results.sort(key=lambda r: r["label"].lower())
    return results, root
