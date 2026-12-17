"""Find how each new site exposes a result total. Writes app/count_probe.txt (no credentials involved)."""
import os, re, sys, urllib.request, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__))
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36",
     "Accept-Language": "en-US,en;q=0.9"}
q = urllib.parse.quote_plus("blonde")
URLS = [("pictoa search", f"https://www.pictoa.com/?s={q}"),
        ("pictoa search p2", f"https://www.pictoa.com/page2.html?s={q}"),
        ("porngif search", f"https://porngif.xxx/?s={q}"),
        ("pornhub albums", f"https://www.pornhub.com/albums/search?search={q}&page=1"),
        ("pornhub gifs", f"https://www.pornhub.com/gifs/search?search={q}&page=1"),
        ("elitebabes posts", f"https://www.elitebabes.com/wp-json/wp/v2/posts?search={q}&per_page=1")]
out = []
for name, url in URLS:
    out.append("=== " + name + "  " + url)
    try:
        req = urllib.request.Request(url, headers=H)
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read().decode("utf-8", "replace")
            out.append(f"status {r.status} len {len(body)}")
            for k, v in r.headers.items():
                if k.lower().startswith("x-wp") or k.lower() == "content-range":
                    out.append(f"header {k}: {v}")
    except Exception as ex:
        out.append("ERROR " + repr(ex)); continue
    txt = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", body)
    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", txt))
    for m in list(re.finditer(r"[^.]{0,50}\b\d[\d,\. ]*\s*(?:results?|albums?|galleries|gifs?|videos?|photos?|pics|images|items|found)\b[^.]{0,40}", plain, re.I))[:8]:
        out.append("count-text: " + m.group(0).strip())
    nums = [int(a or b or c) for a, b, c in re.findall(r"page(\d+)\.html|[?&]page=(\d+)|/page/(\d+)", body)]
    out.append("page links max: " + (str(max(nums)) if nums else "none") + f" (n={len(nums)})")
    for m in list(re.finditer(r"(?:pagination|paging|page-numbers|last)[^>]{0,200}", body, re.I))[:3]:
        out.append("pager: " + m.group(0)[:200])
open(os.path.join(HERE, "count_probe.txt"), "w", encoding="utf-8").write("\n".join(out))
print("done", len(out))
