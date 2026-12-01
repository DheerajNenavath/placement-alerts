#!/usr/bin/env python3
"""IITB placement blog -> ntfy push alerts (filtered).

  checker.py login     open a visible browser; you log in by hand (SSO); session saved to state.json
  checker.py check     headless check; alert only on walk-ins and watched roll numbers / names
  checker.py dryrun    run the filter over the posts on the first pages, print matches, send nothing

No password is ever asked for or stored here. state.json holds only browser cookies (chmod 600).
"""
import hashlib
import json
import logging
import os
import re
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urljoin

HERE = Path(__file__).resolve().parent
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(HERE / ".browsers"))

import requests  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

# Cloud mode (GitHub Actions): config comes from the CONFIG_JSON secret, run state
# lives in RUNSTATE_DIR (encrypted between runs by ci_state.py), logs show counts only.
CLOUD = os.environ.get("CLOUD") == "1"
CONFIG = json.loads(os.environ["CONFIG_JSON"]) if os.environ.get("CONFIG_JSON") else \
    json.loads((HERE / "config.json").read_text())
DATA = Path(os.environ.get("RUNSTATE_DIR", HERE))
STATE = DATA / "state.json"
SEEN = DATA / "seen.json"
STATUS = DATA / "status.json"
LOGIN_CMD = ("cd ~/Documents/PlacementAlerts && .venv/bin/python checker.py login && ./upload_login.sh"
             if CLOUD else f"cd {HERE} && .venv/bin/python checker.py login")
PAGES = CONFIG.get("pages_to_scan", 2)  # 10 posts per page

log = logging.getLogger("placements")
log.setLevel(logging.INFO)
_h = logging.StreamHandler(sys.stdout) if CLOUD else \
    RotatingFileHandler(HERE / "checker.log", maxBytes=1_000_000, backupCount=1)
_h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(_h)


# ---------- helpers ----------
def load_json(p, default):
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(p, data):
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(p)


def save_state(context):
    context.storage_state(path=str(STATE))  # includes session cookies
    os.chmod(STATE, 0o600)


def notify(title, body, click=None, tags=None, priority=None):
    url = f"{CONFIG['ntfy_server'].rstrip('/')}/{CONFIG['ntfy_topic']}"
    headers = {"Title": title[:120].encode("utf-8")}
    if click:
        headers["Click"] = click
    if tags:
        headers["Tags"] = ",".join(tags)
    if priority:
        headers["Priority"] = priority
    r = requests.post(url, data=body[:300].encode("utf-8"), headers=headers, timeout=20)
    log.info("ntfy POST %s -> %s", "(hidden)" if CLOUD else title[:60], r.status_code)
    return r.status_code


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def hours_between(a, b):
    try:
        return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 3600
    except (TypeError, ValueError):
        return None


def on_sso(url):
    return "sso.iitb.ac.in" in url


# ---------- matching ----------
WALKIN_RE = re.compile(r"walk[\s\-]*ins?\b", re.I)
SEP = r"[\s.,_\-]*"  # tolerated between name parts (spaces, line breaks, dots)


def _name_patterns(name):
    parts = [p for p in re.split(r"[\s.]+", name.lower()) if p]
    pats = [SEP.join(map(re.escape, parts))]  # full name, in order
    if len(parts) >= 2:  # first + last adjacent in either order, middle parts optional
        first, last = re.escape(parts[0]), re.escape(parts[-1])
        mid = "".join(f"(?:{re.escape(m)}{SEP})?" for m in parts[1:-1])
        pats.append(rf"{first}{SEP}{mid}{last}")
        pats.append(rf"{last}{SEP}{mid}{first}")
    return re.compile(r"\b(?:" + "|".join(pats) + r")\b", re.I)


WATCH = CONFIG.get("watch", {})
ROLL_RES = [re.compile(rf"\b{re.escape(r)}\b", re.I) for r in WATCH.get("roll_numbers", [])]
NAME_RES = [_name_patterns(n) for n in WATCH.get("names", [])]


def classify(post):
    """Return (is_walkin, matched_roll, matched_name)."""
    text = post["title"] + " \n " + post["text"]
    return (bool(WALKIN_RE.search(text)),
            any(r.search(text) for r in ROLL_RES),
            any(r.search(text) for r in NAME_RES))


def alert_for(post, walkin, roll, name):
    if roll or name:
        which = " and ".join(w for w, ok in (("roll no", roll), ("name", name)) if ok)
        title = ("MATCH: " + ("WALK-IN: " if walkin else "") + post["title"])
        body = f"Matched {which} in: {post['title']}"
        tags = ["rotating_light"] + (["walking"] if walkin else [])
        return title, body, tags, "urgent"
    if walkin:
        return "WALK-IN: " + post["title"], post["text"] or post["title"], ["walking"], "high"
    return None


# ---------- parser ----------
def parse_posts(html, base_url):
    """WordPress: <article id="post-NNNN"> with h3.entry-title > a,
    time.entry-date[datetime], div.entry-content (shortlists are inline tables)."""
    soup = BeautifulSoup(html, "html.parser")
    posts = []
    for art in soup.select("article[id^=post-]"):
        h = art.select_one(".entry-title")
        if not h:
            continue
        a = h.find("a", href=True)
        c = art.select_one(".entry-content")
        t = art.select_one("time.entry-date") or art.find("time")
        posts.append({
            "id": art["id"],
            "title": " ".join(h.get_text(" ", strip=True).split()),
            "date": (t.get("datetime") or t.get_text(strip=True)) if t else "",
            "text": " ".join(c.get_text(" ", strip=True).split()) if c else "",
            "link": urljoin(base_url, a["href"]) if a else base_url,
            "truncated": bool(art.select_one(".more-link")),
        })
    return posts


def fetch_posts(page):
    """Load the first PAGES listing pages; open a post's own page if its body is cut off."""
    base = CONFIG["blog_url"]
    posts, ids = [], set()
    for n in range(1, PAGES + 1):
        page.goto(base if n == 1 else f"{base}?paged={n}", wait_until="networkidle", timeout=60000)
        if on_sso(page.url):
            return None
        for p in parse_posts(page.content(), base):
            if p["id"] not in ids:
                ids.add(p["id"])
                posts.append(p)
    for p in posts:
        if p["truncated"]:
            page.goto(p["link"], wait_until="networkidle", timeout=60000)
            full = parse_posts(page.content(), p["link"])
            if full:
                p["text"] = full[0]["text"]
    return posts


def digest(post):
    return hashlib.sha1((post["title"] + "\n" + post["text"]).encode()).hexdigest()[:16]


# ---------- commands ----------
def cmd_login():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        ctx = browser.new_context(storage_state=str(STATE) if STATE.exists() else None)
        page = ctx.new_page()
        page.goto(CONFIG["blog_url"])
        print("Log in in the browser window (captcha / OTP, tick 'remember'). Waiting up to 5 min...")
        page.wait_for_url(lambda u: "campus.placements.iitb.ac.in" in u and not on_sso(u),
                          timeout=CONFIG["login_timeout_seconds"] * 1000)
        page.wait_for_load_state("networkidle")
        save_state(ctx)
        browser.close()
    save_json(STATUS, {"expired_alert_sent": False, "login_at": now_iso(),
                       "last_ok_at": None, "expired_at": None})
    print("Session saved to state.json.")
    log.info("login ok, state saved")


def _load_posts():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(storage_state=str(STATE))
        posts = fetch_posts(ctx.new_page())
        if posts is not None:
            save_state(ctx)  # persist refreshed cookies
        browser.close()
    return posts


def cmd_check():
    status = load_json(STATUS, {"expired_alert_sent": False})
    if not STATE.exists():
        log.warning("no state.json; run login first")
        return 1
    posts = _load_posts()
    if posts is None:
        if not status.get("expired_at"):  # first check redirected to SSO
            status["expired_at"] = now_iso()
            save_json(STATUS, status)
        lasted = hours_between(status.get("login_at"), status["expired_at"])
        lasted_txt = f"Session lasted {lasted:.1f}h. " if lasted is not None else ""
        log.warning("session expired (%s)", lasted_txt.strip() or "login time unknown")
        if not status.get("expired_alert_sent"):
            notify("Placement blog: log in again",
                   f"{lasted_txt}Session expired. On your Mac run:\n{LOGIN_CMD}",
                   tags=["warning"])
            status["expired_alert_sent"] = True
            save_json(STATUS, status)
        return 2
    status["expired_alert_sent"] = False
    status["expired_at"] = None
    status["last_ok_at"] = now_iso()
    save_json(STATUS, status)

    seen = load_json(SEEN, None)
    if isinstance(seen, list):  # old format: list of ids -> treat as already handled
        seen = {i: {"hash": None, "alerted": True} for i in seen}
    if seen is None:
        seen = {p["id"]: {"hash": digest(p), "alerted": False} for p in posts}
        save_json(SEEN, seen)
        log.info("first run, %d posts marked seen", len(posts))
        return 0

    sent = 0
    for post in reversed(posts):  # oldest first
        h = digest(post)
        prev = seen.get(post["id"])
        if prev and (prev["hash"] in (None, h)):
            if prev["hash"] is None:
                prev["hash"] = h
            continue
        walkin, roll, name = classify(post)
        if prev:  # edited post: only alert if a roll/name match newly appears
            alert = alert_for(post, False, roll, name) if (roll or name) and not prev.get("alerted") else None
        else:
            alert = alert_for(post, walkin, roll, name)
        ok = True
        if alert:
            title, body, tags, prio = alert
            ok = notify(title, body, click=post["link"], tags=tags, priority=prio) == 200
            sent += ok
        if ok:
            seen[post["id"]] = {"hash": h, "alerted": bool(alert) or bool(prev and prev.get("alerted"))}
    save_json(SEEN, seen)
    log.info("check ok: %d posts scanned, %d alerts", len(posts), sent)
    return 0


def cmd_dryrun():
    posts = _load_posts()
    if posts is None:
        print("session expired; run login")
        return 2
    for p in posts:
        walkin, roll, name = classify(p)
        rules = [r for r, ok in (("walk-in", walkin), ("roll", roll), ("name", name)) if ok]
        print(f"{p['id']:>10}  {', '.join(rules) or '-':<20} {p['title'][:80]}")
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "login":
            sys.exit(cmd_login())
        elif cmd == "check":
            sys.exit(cmd_check())
        elif cmd == "dryrun":
            sys.exit(cmd_dryrun())
        print(__doc__)
        sys.exit(64)
    except Exception:
        log.exception("%s failed", cmd)
        raise
