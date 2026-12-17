"""App settings (plain JSON next to the program) and the per-site credential fields shown in Settings."""
import json
import os
from pathlib import Path

APP_VERSION = "0.1.14"
APP_DIR = Path(__file__).resolve().parent.parent
SETTINGS_FILE = APP_DIR / "collector_settings.json"

# (site id, constructor argument, label, help). Site ids match sources/*.id.
CRED_FIELDS = [
    ("reddit", None, None, None),
    ("e621", "user_id", "e621 username", "Optional. With an API key it lifts limits and shows more posts."),
    ("e621", "api_key", "e621 API key", "Optional. Account > Manage API access."),
    ("danbooru", "user_id", "Danbooru username", "Optional. Free anonymous searches are limited to 2 tags."),
    ("danbooru", "api_key", "Danbooru API key", "Optional. Profile > API keys."),
    ("gelbooru", "user_id", "Gelbooru user ID", "Your account NUMBER (not username). rule34.xxx > Account > Options > API Access Credentials shows it after user_id=. Needed with the key."),
    ("gelbooru", "api_key", "Gelbooru API key", "Optional."),
    ("rule34", "user_id", "Rule34 user ID", "Your account NUMBER (not username). rule34.xxx > Account > Options > API Access Credentials shows it after user_id=. Needed with the key."),
    ("rule34", "api_key", "Rule34 API key", "Rule34 now requires one. On rule34.xxx > Account > Options, tick Generate New Key? and Save; copy the long text after api_key= (up to &user_id). You may paste the whole line here."),
    ("rule34", "cookie", "Rule34 browser cookie", "Optional. If the website shows a CAPTCHA, click Connect browser and pass it normally."),
    ("rule34", "user_agent", "Rule34 browser ID", "Filled by Connect browser. Must match the browser session that passed the CAPTCHA."),
    ("wallhaven", "api_key", "Wallhaven API key", "Free, from account settings. Needed for NSFW results."),
    ("lemmy", "api_key", "Lemmy login token", "Your account's JWT. Needed to see NSFW posts."),
    ("lemmy", "instance", "Lemmy home instance", "e.g. lemmy.world - where your account lives."),
    ("hentaifoundry", "cookie", "Hentai Foundry cookie", "Needed: the site blocks scripts. Click Connect browser, pass the check in the window that opens. Or paste your browser's Cookie header by hand. It expires."),
    ("hentaifoundry", "user_agent", "Hentai Foundry browser ID", "Filled by Connect browser. Must match the browser that passed the check; leave blank for a pasted cookie."),
    ("pornhub_images", "cookie", "Pornhub cookie", "Needed for Pornhub Photos and GIFs (members only). Click Connect browser, log in in the window that opens (Google login works), then close that window. It expires."),
    ("pornhub_images", "user_agent", "Pornhub browser ID", "Filled by Connect browser. Must match the browser that logged in."),
    ("kemono", "base_url", "Kemono address", "Optional. Only if the site moved: its current web address, e.g. https://kemono.su"),
    ("coomer", "base_url", "Coomer address", "Optional. Only if the site moved: its current web address, e.g. https://coomer.su"),
    ("freesound", "api_key", "Freesound API key", "Free, from freesound.org/apiv2/apply."),
]
CRED_FIELDS = [f for f in CRED_FIELDS if f[1]]

DEFAULTS = {
    "output_dir": str(APP_DIR.parent / "collections"),
    "last_collection": "My collection",
    "limit": 50,
    "types": ["image", "video"],
    "randomize": False,
    "parallel_sites": 3,    # different sites searched at the same time
    "max_file_mb": 0,       # 0 = no limit
    "find_skip": [],        # site ids left out of Find (Search... button)
    "check_updates": True,  # ask GitHub at start-up whether a newer version exists
    "credentials": {},      # {site id: {argument: value}}
    "recent_sources": [],
}


def load():
    data = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            data.update(saved)
    except (OSError, ValueError):
        pass
    # A copied/moved app keeps pointing at the old copy's folder: fall back to ours.
    out = str(data.get("output_dir") or "")
    default = DEFAULTS["output_dir"]
    if (not out or not os.path.isabs(out)
            or (os.path.basename(out.rstrip("\\/")).lower() == "collections"
                and os.path.normcase(os.path.abspath(out)) != os.path.normcase(os.path.abspath(default)))):
        data["output_dir"] = default
    if not isinstance(data.get("credentials"), dict):
        data["credentials"] = {}
    return data


def save(data):
    tmp = str(SETTINGS_FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SETTINGS_FILE)


def credentials_for(data):
    """{site: {arg: value}} with empty values dropped, ready for Source(**creds)."""
    out = {}
    for site, args in (data.get("credentials") or {}).items():
        clean = {k: str(v).strip() for k, v in (args or {}).items() if str(v).strip()}
        if clean:
            out[site] = clean
    if "pornhub_images" in out:                      # Photos and GIFs share one login
        out.setdefault("pornhub_gifs", dict(out["pornhub_images"]))
    return out
