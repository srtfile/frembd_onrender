#!/usr/bin/env python3
"""
Frembed Shortcut Resolver — Flask API + Web UI
Deploy on Render: web service, Python, start command = gunicorn app:app
"""

from __future__ import annotations

import base64
import html
import json
import re
import os
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

from flask import Flask, jsonify, render_template, request
import requests as req_lib

app = Flask(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────

MEDIA_EXTS = (".m3u8", ".mpd", ".mp4", ".webm", ".mkv", ".ts")
TOKEN_KEYS = {"token","t","s","e","hash","signature","sig","key","auth","expires"}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

SLOT_RE   = re.compile(r"^link\d+(?:vostfr|vo)?$")
PACKER_RE = re.compile(
    r"eval\(function\(p,a,c,k,e,d\)\{.*?\}\s*\("
    r"'(?P<payload>.*?)',\s*(?P<radix>\d+),\s*(?P<count>\d+),"
    r"'(?P<keys>.*?)'\.split\('\|'\)\s*\)\s*\)",
    re.DOTALL,
)
MU_RE     = re.compile(r"[?&]mu=([^&\s'\"<>]+)")
MEDIA_RE  = re.compile(
    r"https?://[^\s'\"<>\\]+?(?:\.m3u8|\.mpd|\.mp4|\.webm|\.mkv|\.ts)(?:\?[^\s'\"<>\\]*)?",
    re.IGNORECASE,
)
URL_RE    = re.compile(r"https?://[^\s'\"<>\\)]+", re.IGNORECASE)

# ─────────────────────────────────────────────────────────────────────────────
# Utilities
# ─────────────────────────────────────────────────────────────────────────────

def uniq(lst):
    seen, out = set(), []
    for v in lst:
        if v and v not in seen:
            seen.add(v); out.append(v)
    return out

def is_media(url):
    return any(urlparse(url).path.lower().endswith(e) for e in MEDIA_EXTS)

def clean(url):
    return html.unescape(url or "").strip().strip("\"'<>")

# SC-6: base64 auto-decode
def try_b64(text):
    s = text.strip()
    if len(s) < 40 or len(s) % 4:
        return text
    if not re.fullmatch(r"[A-Za-z0-9+/=\r\n]+", s):
        return text
    try:
        dec = base64.b64decode(s, validate=True).decode("utf-8", errors="replace")
        if any(m in dec for m in ("<html", "{", "http")):
            return dec
    except Exception:
        pass
    return text

# SC-5: Dean-Edwards packer
def _base_n(num, radix):
    alpha = "0123456789abcdefghijklmnopqrstuvwxyz"
    if num == 0: return "0"
    chars = []
    while num:
        num, rem = divmod(num, radix)
        chars.append(alpha[rem])
    return "".join(reversed(chars))

def unpack_packer(text):
    decoded = []
    for m in PACKER_RE.finditer(text):
        try:
            payload = m.group("payload").encode().decode("unicode_escape")
            radix   = int(m.group("radix"))
            count   = int(m.group("count"))
            keys    = m.group("keys").encode().decode("unicode_escape").split("|")
            for i in range(count - 1, -1, -1):
                if i < len(keys) and keys[i]:
                    payload = re.sub(
                        r"\b" + re.escape(_base_n(i, radix)) + r"\b",
                        keys[i], payload
                    )
            decoded.append(payload)
        except Exception:
            continue
    return decoded

def scan_text(text, base_url=""):
    text = try_b64(text or "")
    bodies = [text] + unpack_packer(text)
    all_urls, media = [], []
    for body in bodies:
        body = html.unescape(body)
        for mu in MU_RE.findall(body):            # SC-4
            u = clean(unquote(mu))
            if u:
                all_urls.append(u)
                if is_media(u): media.append(u)
        for m in URL_RE.finditer(body):
            u = clean(unquote(m.group(0)))
            all_urls.append(u)
        for m in MEDIA_RE.finditer(body):
            u = clean(unquote(m.group(0)))
            if u not in media: media.append(u)
    for u in all_urls:
        if is_media(u) and u not in media: media.append(u)
    return uniq(all_urls), uniq(media)

def extract_tokens(urls):
    found, seen = [], set()
    for url in urls:
        for key, vals in parse_qs(urlparse(url).query, keep_blank_values=True).items():
            if key.lower() not in TOKEN_KEYS: continue
            for v in vals:
                sig = (urlparse(url).netloc, key)
                if sig in seen: continue
                seen.add(sig)
                short = f"{v[:6]}...{v[-6:]}" if len(v) > 12 else "***"
                found.append({"host": urlparse(url).netloc, "param": key, "redacted": short})
    return found

# ─────────────────────────────────────────────────────────────────────────────
# HTTP Session
# ─────────────────────────────────────────────────────────────────────────────

class HTTP:
    def __init__(self, timeout=20):
        self.s = req_lib.Session()
        self.s.headers.update(HEADERS)
        self.t = timeout

    def get(self, url, referer="", redirects=True):
        h = {"Referer": referer} if referer else {}
        return self.s.get(url, headers=h, timeout=self.t, allow_redirects=redirects)

# ─────────────────────────────────────────────────────────────────────────────
# Resolver
# ─────────────────────────────────────────────────────────────────────────────

class FrembedShortcut:
    def __init__(self, timeout=20):
        self.http = HTTP(timeout)

    def resolve(self, embed_url):
        out = {
            "input": embed_url, "ids": {}, "slots": [],
            "providers": [], "media": [], "tokens": [],
            "notes": [], "errors": [], "status": "pending",
        }
        ids = self._parse_url(embed_url)
        out["ids"] = ids

        try:
            first = self.http.get(embed_url)
            base  = f"{urlparse(first.url).scheme}://{urlparse(first.url).netloc}"
        except Exception as e:
            out["errors"].append(f"initial fetch: {e}")
            out["status"] = "error"
            return out

        referer = f"{base}/films?id={quote(ids['id'])}"

        # SC-1
        slots = self._sc1_api_films(base, ids, referer, out)

        # SC-2 fallback
        if not slots:
            out["notes"].append("SC-1 failed — guessing link1…link7.")
            slots = [
                {"name": f"link{n}",
                 "url": f"{base}/api/stream?type={ids['kind']}&tmdb={quote(ids['id'])}&server=link{n}"}
                for n in range(1, 8)
            ]
        out["slots"] = slots

        all_media = []
        for slot in slots:
            media = self._sc2_resolve_slot(slot, referer, out)
            all_media.extend(media)
            if all_media and len(out["providers"]) >= 2:
                break

        out["media"]  = uniq(all_media)
        out["tokens"] = extract_tokens(out["media"])
        out["status"] = (
            "resolved"    if out["media"]
            else "blocked" if any("captcha" in n.lower() or "drm" in n.lower() for n in out["notes"])
            else "no_media_found"
        )
        return out

    def _sc1_api_films(self, base, ids, referer, out):
        url = f"{base}/api/films?id={quote(ids['id'])}&idType={ids['id_type']}"
        slots = []
        try:
            resp = self.http.get(url, referer=referer)
            data = self._parse_json(resp.text)
            if isinstance(data, dict):
                for key in ("tmdb","imdb","title","year","quality","version"):
                    if data.get(key) is not None:
                        out["ids"][key] = str(data[key])
                for key, val in data.items():
                    if SLOT_RE.match(key) and val:
                        slots.append({"name": key, "url": urljoin(base, str(val))})
                out["notes"].append(f"SC-1: api/films → {len(slots)} slot(s).")
            else:
                out["notes"].append("SC-1: api/films returned no JSON.")
        except Exception as e:
            out["errors"].append(f"SC-1: {e}")
        return slots

    def _sc2_resolve_slot(self, slot, referer, out):
        try:
            resp = self.http.get(slot["url"], referer=referer, redirects=False)
        except Exception as e:
            out["errors"].append(f"SC-2 {slot['name']}: {e}")
            return []
        location = resp.headers.get("location") or resp.headers.get("Location")
        if not location:
            _, media = scan_text(resp.text, resp.url)
            return media
        provider_url = urljoin(slot["url"], location)
        out["providers"].append({"slot": slot["name"], "url": provider_url})
        final = self._sc3_follow_chain(provider_url, referer, out)
        if final is None: return []
        return self._sc4567_scrape(final, out)

    def _sc3_follow_chain(self, start, referer, out, limit=24):
        current, last_ref = start, referer
        for _ in range(limit):
            try:
                resp = self.http.get(current, referer=last_ref, redirects=False)
            except Exception as e:
                out["errors"].append(f"SC-3: {e}")
                return None
            loc = resp.headers.get("location") or resp.headers.get("Location")
            if resp.status_code in (301,302,303,307,308) and loc:
                nxt = urljoin(current, loc)
                out["providers"].append({"hop": nxt})
                last_ref, current = current, nxt
                continue
            return resp
        out["errors"].append(f"SC-3: chain > {limit} hops")
        return None

    def _sc4567_scrape(self, resp, out):
        host    = urlparse(resp.url).netloc.lower()
        lowered = try_b64(resp.text).lower()
        if "captcha" in lowered or "need_captcha" in lowered:
            out["notes"].append(f"{host}: CAPTCHA wall.")
            return []
        if "drm" in lowered and "widevine" in lowered:
            out["notes"].append(f"{host}: Widevine DRM.")
            return []
        if resp.status_code in (401,403,429,503):
            out["notes"].append(f"{host}: HTTP {resp.status_code} blocked.")
            return []
        all_urls, media = scan_text(resp.text, resp.url)
        if not media:
            same_origin = urlparse(resp.url).netloc
            js_files = [u for u in all_urls
                        if urlparse(u).netloc == same_origin and u.endswith(".js")]
            for js_url in js_files[:20]:
                try:
                    js_resp = self.http.get(js_url, referer=resp.url)
                    _, js_media = scan_text(js_resp.text, js_resp.url)
                    if js_media:
                        out["notes"].append(f"SC-7: found in JS: {js_url}")
                        media.extend(js_media)
                        break
                except Exception:
                    continue
        return uniq(media)

    @staticmethod
    def _parse_url(url):
        parsed = urlparse(url)
        parts  = [p for p in parsed.path.split("/") if p]
        kind, mid = "movie", ""
        if "embed" in parts:
            i    = parts.index("embed")
            kind = parts[i+1] if len(parts) > i+1 else "movie"
            mid  = parts[i+2] if len(parts) > i+2 else ""
        elif parts:
            mid = parts[-1]
        kind = "tv" if kind in ("tv","series","show") else "movie"
        return {
            "kind": kind, "id": mid,
            "id_type": "imdb" if mid.startswith("tt") else "tmdb",
            "host": parsed.netloc,
        }

    @staticmethod
    def _parse_json(text):
        text = try_b64(text)
        for attempt in (text,):
            try: return json.loads(attempt)
            except Exception: pass
        try:
            return json.loads(base64.b64decode(text.strip()).decode("utf-8", errors="replace"))
        except Exception:
            return None

# ─────────────────────────────────────────────────────────────────────────────
# Flask routes
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/resolve")
def api_resolve():
    url = request.args.get("url", "").strip()
    if not url:
        return jsonify({"error": "Missing ?url= parameter"}), 400
    if not url.startswith("http"):
        return jsonify({"error": "URL must start with http:// or https://"}), 400
    timeout = min(int(request.args.get("timeout", 20)), 60)
    try:
        resolver = FrembedShortcut(timeout=timeout)
        result   = resolver.resolve(url)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e), "status": "error"}), 500

@app.route("/health")
def health():
    return jsonify({"ok": True})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
