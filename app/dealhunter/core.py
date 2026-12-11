"""
Deal Hunter - scanning engine.

Pure standard library. Knows nothing about the GUI: it finds listings, judges
their condition, scores them against the UK market, and stores the results.

Sources: eBay UK (Buy It Now, Refurbished, auctions ending soon) through the
official Browse API, and CeX through the stock-search service its own website
uses. Everything after fetching - the UK check, condition gates, scoring and
storage - is shared, so a listing is judged the same way wherever it came from.
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import sqlite3
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from . import __version__
from .paths import CONFIG_PATH, DATA_DIR, DB_PATH, TOKEN_CACHE

EBAY_OAUTH_URL = "https://api.ebay.com/identity/v1/oauth2/token"
EBAY_BROWSE_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
EBAY_SCOPE = "https://api.ebay.com/oauth/api_scope"

USER_AGENT = f"deal-hunter/{__version__} (personal use)"

# CeX searches its stock through Algolia, reached via a proxy on CeX's own
# domain with a search-only key that every visitor's browser is handed (it can
# read the index and nothing else). These values were read from uk.webuy.com
# in September 2026 - its appsettings call returns them as algoliaAppId,
# algoliaSearchAppKey and algoliaIndexName. If CeX rotates the key, the Test
# button on the Settings tab says so; put the new values in config.json as
# cex_app_id / cex_api_key / cex_index and nothing else needs to change.
CEX_SEARCH_HOST = "https://search.webuy.io"
CEX_APP_ID = "LNNFEEWZVA"
CEX_API_KEY = "bf79f2b6699e60a18ae330a1248b452c"
CEX_INDEX = "prod_cex_uk"
CEX_PRODUCT_URL = "https://uk.webuy.com/product-detail?id="
# The search proxy sits behind Cloudflare, which is happier with a browser-shaped
# request than a bare Python one.
CEX_USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36")

# Replaced by the app so log lines reach the UI as well as the console.
LOG_SINK = None


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #

def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except (OSError, ValueError, AttributeError):
        pass  # no console (windowed build) or the pipe went away
    if LOG_SINK is not None:
        try:
            LOG_SINK(line)
        except Exception:
            pass


def money(value) -> float:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #

DEFAULT_CONFIG = {
    "marketplace": "EBAY_GB",
    "currency": "GBP",
    "poll_interval_minutes": 40,
    "ebay_daily_call_budget": 4500,
    "min_seller_feedback_pct": 90.0,
    "min_seller_feedback_score": 5,
    "baseline_sample_size": 100,
    "baseline_max_age_hours": 12,
    "listing_expiry_days": 7,
    "quality_mode": "balanced",  # strict | balanced | loose
    "dark": True,                # older files' Light/Dark flag; "theme" (phosphor | dark | light) wins when set
    "global_exclude_terms": [
        # dead or dying
        "for parts", "spares", "spares or repair", "spares repairs", "repair",
        "repairs", "faulty", "broken", "cracked", "smashed", "damaged",
        "not working", "non working", "doesn't work", "does not work", "no power",
        "won't turn on", "wont turn on", "no display", "no boot", "dead",
        "water damage", "liquid damage", "untested", "as is", "as-is", "unknown fault",
        "spares/repair", "salvage", "incomplete", "missing keys", "missing parts",
        "read description", "read carefully", "please read",
        # locked / unusable
        "icloud locked", "icloud lock", "activation lock", "find my on",
        "mdm locked", "efi locked", "firmware locked", "passcode locked",
        "network locked", "blacklisted", "bad esn", "no imei",
        # not the actual item
        "screen only", "lcd only", "display only", "case only", "shell only",
        "cover only", "empty box", "box only", "logic board", "motherboard",
        "top case", "palmrest", "bezel", "hinge", "keyboard only", "charger only",
        "cable only", "battery only", "housing", "manual only", "poster",
        "sticker", "decal", "skin", "replica", "dummy", "model only", "prop",
        "faulty spares", "job lot",
    ],
    # Accessories made *for* the thing, which share its name: "Transparent
    # case for MacBook", "charger for ThinkPad T480". Kept apart from
    # global_exclude_terms because that list is saved in config.json, so an
    # addition to it never reaches an existing install; these always apply.
    "accessory_terms": [
        "case for", "cover for", "sleeve for", "bag for", "skin for", "shell for",
        "protector for", "screen protector", "tempered glass", "keyboard cover",
        "charger for", "adapter for", "adaptor for", "cable for", "lead for",
        "battery for", "replacement for", "compatible with", "compatible for",
        "strap for", "band for", "mount for", "holder for", "stand for", "dock for",
        "remote for", "parts for", "spare for", "filter for", "lens cap", "lens hood",
        "ear tips", "eartips", "stickers for",
        "case only", "box only", "empty box", "manual only", "cookbook",
        "recipe book", "boot liner", "blade pack", "bottom cover", "base cover",
        "bottom case", "palmrest", "touchpad", "sim tray", "storage case",
        "with parts", "for bmw", "for audi", "for volvo", "for ford",
    ],
    "working_terms": [
        "fully working", "full working order", "in working order", "works perfectly",
        "works great", "works well", "working order", "tested working", "fully tested",
        "tested and working", "boots", "boots up", "powers on", "fully functional",
        "functional", "excellent condition", "very good condition", "good condition",
        "great condition", "immaculate", "mint condition", "pristine", "like new",
        "refurbished", "refurb", "professionally refurbished", "serviced",
        "perfect working", "no faults", "no issues", "fault free", "ready to use",
    ],
    "trusted_conditions": [
        "new", "new (other)", "new with box", "new without box", "new with tags",
        "open box", "certified - refurbished", "certified refurbished",
        "excellent - refurbished", "very good - refurbished", "good - refurbished",
        "seller refurbished", "manufacturer refurbished", "refurbished",
    ],
    "banned_conditions": [
        "for parts or not working", "for parts", "parts only", "not working",
    ],
    "auction_ending_within_hours": 12,
    "refurbished_discount_allowance": 15,
    # CeX: which grades to accept (A best, C most worn - all three are tested
    # and carry the same warranty), what to add for delivery so totals are
    # honest, and which stores count as local (shown when they have it in).
    # No stores to begin with: put the towns of the CeX shops you can get to in
    # config.json, e.g. ["Cardiff", "Bristol"].
    "cex_grades": ["A", "B", "C"],
    "cex_delivery_charge": 0.0,
    "cex_local_stores": [],
    # Towns whose shop stock counts as "local" (collection-only Cash Converters
    # stock is otherwise dropped). Shop searches are cached for shop_cache_hours
    # so automatic scans don't hammer three shops every 40 minutes. Empty to begin
    # with: add the towns you can get to in config.json, e.g. ["Cardiff", "Bristol"].
    "local_towns": [],
    "shop_cache_hours": 6,
    "cashconverters_pages": 2,
    # Shopify stores read through their public /products.json catalogue. The
    # built-in ones have their own switches; add any other Shopify shop here
    # as {"name": "Shop name", "domain": "www.example.co.uk"} and it is
    # searched under "Your stores". 250 products a page, shopify_max_pages
    # pages per store, re-read every shop_cache_hours.
    "shopify_stores": [],
    "shopify_max_pages": 8,
    "hukd_tags": [],
    # Where the market price comes from. It is the average asking price of
    # comparable listings pooled from every source ticked here - independent of
    # which sources are switched on for hunting, so CeX can be a price
    # reference without its stock filling the table. eBay only counts when
    # API keys are saved; the rest need no keys.
    # Back Market and musicMagpie are off: since late 2026 both answer a plain
    # request with a bot challenge. Their Test buttons say if that changes.
    "market_sources": {
        "ebay": True,
        "cex": True,
        "backmarket": False,
        "musicmagpie": False,
        "cashconverters": True,
        "reboxed": True,
        "hoxtonmacs": True,
        "ur": True,
        "stockmustgo": True,
        "theioutlet": True,
        "cashgenerator": True,
        "harrisoncameras": True,
    },
    # Fewest comparable listings a market price is trusted on.
    "market_min_sample": 5,
    # Like-for-like pricing (pricing.py): the best-looking finds are priced
    # against live eBay listings of their own model rather than the average
    # for the whole watch. Each lookup is one eBay call out of the same daily
    # allowance, so there is a cap per scan, and a sample is reused for
    # model_price_max_age_hours. Needs eBay API keys; without them every find
    # is scored against the watch's average, as before 2.9.
    "model_pricing": True,
    "model_lookups_per_scan": 40,
    "model_price_max_age_hours": 48,
    # A feed post is only shown when it is at least this far under its market
    # price. Posts with no market price to judge by are not shown.
    "feed_min_discount_pct": 10,
    "sites": {
        "ebay": True,
        "ebay_refurbished": True,
        "ebay_auctions": True,
        "cex": True,
        "backmarket": False,
        "musicmagpie": False,
        "cashconverters": True,
        "reboxed": True,
        "hoxtonmacs": True,
        "ur": True,
        "stockmustgo": True,
        "theioutlet": True,
        "cashgenerator": True,
        "harrisoncameras": True,
        "custom_stores": True,
        "hukd": True,
        "reddit_hws": False,
    },
    "watches": [],
}


# Held by anything that reads, changes and writes config.json (the server's
# settings routes share it), so two writers can't undo each other's changes.
# Re-entrant: the server holds it while calling load_config().
CONFIG_LOCK = threading.RLock()


def write_config_file(cfg: dict) -> None:
    """Write config.json via a temp file, so a crash mid-write can't truncate it."""
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


def load_config() -> dict:
    with CONFIG_LOCK:
        if not CONFIG_PATH.exists():
            log(f"No config.json found at {CONFIG_PATH} - writing a starter one.")
            write_config_file(STARTER_CONFIG)
        cfg = dict(DEFAULT_CONFIG)
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"config.json is not valid JSON ({exc.msg} at line {exc.lineno}) - "
                f"fix or delete {CONFIG_PATH}") from exc
        if not isinstance(loaded, dict):
            raise RuntimeError(f"config.json should contain one object - fix or delete {CONFIG_PATH}")
        cfg.update(loaded)
        _adopt_new_watches(cfg)
    return cfg


# The watch queries that shipped before 2.9.1, as a short hash of each. They
# were written "thinkpad t480 OR t490 OR t14", which eBay's API reads as one
# search for a listing containing every one of those words, "or" included - so
# it returned nothing, for every watch but the one with no OR in it. 2.9.1
# sends alternatives in eBay's own form (see ebay_queries) and rewrites each
# so every alternative stands on its own ("thinkpad t480 OR thinkpad t490").
# A watch still carrying its old shipped query is moved to the new one; a
# query that has been edited is left exactly as it is.
_PRE_291_QUERIES = {
    "Laptops - any brand": "c17e75bb03",
    "ThinkPad": "2894ba4011",
    "Dell business laptops": "12aaecfdc8",
    "Gaming laptops": "ee610a384d",
    "Headphones - premium": "7fc9966a0f",
    "Hi-fi separates": "c705ea35c3",
    "Speakers - portable & smart": "c3b7284588",
    "SSDs": "57cdaeac17",
    "Hard drives - desktop & NAS": "aaeb747a2f",
    "NAS & external drives": "8696f36d5b",
    "Memory & RAM": "2d2a09138e",
    "Graphics cards": "12df0c69d2",
    "Monitors": "ad965ad839",
    "Cordless power tools": "f84ff27799",
    "Hand & garden tools": "7b401f74c0",
    "Cameras & lenses": "39666a5fa5",
    "Surface & 2-in-1s": "fa361de317",
    "CPUs": "48e302ca24",
    "Desktop PCs": "4ae659437f",
    "TVs": "45f163b0b7",
    "Raspberry Pi & SBCs": "208462c46c",
    "Robot vacuums": "c4fe1eedc3",
    "Consoles - PS5, Xbox, Switch": "56a2f42488",
    "Vacuums - Dyson & Shark": "3481e5d8fe",
    "Pressure washers & mowers": "e7df1ef0b3",
    "Heaters & dehumidifiers": "3e8b05aa5b",
    "Golf clubs": "fc3dce85b7",
    "Guitars": "fb8393a1c4",
    "Watches - Seiko, Casio, Tissot": "c9ea8fe998",
    "Trainers": "cf42caba0a",
    "Sunglasses": "5dd6e38c74",
    "Pokemon & trading cards": "5d7d0a17c1",
}
CATALOGUE_VERSION = 291


def _upgrade_catalogue(cfg: dict) -> list[str]:
    """One-off changes to watches saved by an older version. Returns what was
    done, for the log."""
    import hashlib
    try:
        if int(cfg.get("catalogue_version") or 0) >= CATALOGUE_VERSION:
            return []
    except (TypeError, ValueError):
        pass
    shipped = {w["name"]: w for w in WATCH_CATALOGUE}
    requeried = relaxed = 0
    for watch in cfg.get("watches") or []:
        if not isinstance(watch, dict) or watch.get("name") not in shipped:
            continue
        new = shipped[watch["name"]]
        digest = hashlib.sha1(str(watch.get("query", "")).encode("utf-8")).hexdigest()[:10]
        if _PRE_291_QUERIES.get(watch["name"]) == digest:
            watch["query"] = new["query"]
            requeried += 1
        # Strict was the shipped setting on 31 watches because eBay searches
        # came back full of parts and broken units. That was the condition
        # filter not working (fixed in 2.9); with it working, Strict throws
        # away every ordinary "Used" listing that doesn't say "tested" in its
        # title - about half of what eBay returns.
        if watch.get("quality_mode") == "strict" and new.get("quality_mode") == "balanced":
            watch["quality_mode"] = "balanced"
            relaxed += 1
    cfg["catalogue_version"] = CATALOGUE_VERSION
    done = []
    if requeried:
        done.append(f"{requeried} watch search(es) rewritten so eBay understands them")
    if relaxed:
        done.append(f"{relaxed} watch(es) moved from Strict to Balanced (change any back on the Watches tab)")
    return done


def _adopt_new_watches(cfg: dict) -> None:
    """Add watches that a newer version brought to a config.json that predates
    them. Without this an upgraded install never sees anything new, because
    config.json holds the whole catalogue from the day it was first written.
    Existing watches are left exactly as the user has them."""
    watches = cfg.get("watches")
    if not isinstance(watches, list):
        return
    have = {w.get("name") for w in watches if isinstance(w, dict)}
    added = [dict(w) for w in WATCH_CATALOGUE if w["name"] not in have]
    # Sources a newer version brought get their default on/off state too;
    # the user's choices on the existing ones are kept.
    sites = cfg.get("sites")
    new_sites = []
    if isinstance(sites, dict):
        for key, default in DEFAULT_CONFIG["sites"].items():
            if key not in sites:
                sites[key] = default
                new_sites.append(key)
    had_version = cfg.get("catalogue_version")
    upgraded = _upgrade_catalogue(cfg)
    if not added and not new_sites and cfg.get("catalogue_version") == had_version:
        return
    watches.extend(added)
    try:
        write_config_file(cfg)
        for line in upgraded:
            log("Upgraded: " + line)
        if added:
            log(f"Added {len(added)} new watch(es) from this version: "
                + ", ".join(w["name"] for w in added))
        if new_sites:
            log("New sources from this version: " + ", ".join(new_sites)
                + " (see Settings to switch them on or off)")
    except OSError as exc:
        log(f"Could not save the new watches to config.json: {exc}")


def downloads_dir() -> Path:
    """The user's Downloads folder - where anything saved for the user lands
    unless they have chosen somewhere else in Settings."""
    if os.name == "nt":
        # Windows can relocate Downloads, so ask the shell rather than assume.
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                            ("Data3", wintypes.WORD), ("Data4", wintypes.BYTE * 8)]

            downloads = GUID(0x374DE290, 0x123F, 0x4565,
                             (wintypes.BYTE * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
            buf = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(downloads), 0, None,
                                                          ctypes.byref(buf)) == 0:
                found = buf.value
                ctypes.windll.ole32.CoTaskMemFree(buf)
                if found and os.path.isdir(found):
                    return Path(found)
        except Exception:
            pass
    home = Path.home()
    candidate = home / "Downloads"
    return candidate if candidate.is_dir() else home


def default_save_dir(cfg: dict | None = None) -> Path:
    """Where saved files go: the "save_dir" setting if it points at a real
    folder, otherwise Downloads. Config, keys and logs are not affected."""
    chosen = str((cfg or {}).get("save_dir") or "").strip()
    if chosen:
        path = Path(chosen).expanduser()
        if path.is_dir():
            return path
    return downloads_dir()


# --------------------------------------------------------------------------- #
# eBay API client
# --------------------------------------------------------------------------- #

# eBay allows 5,000 Browse API calls a day per keyset. Nothing here relies on
# knowing when eBay's "day" starts: the app counts its own calls over a ROLLING
# 24 hours and keeps that under a budget, which is under the limit whatever
# the reset time is. Automatic scans stop at the budget (4,500 by default -
# "ebay_daily_call_budget" in config.json, 100 to 4,900); scans you start by
# hand may use the headroom above it, up to MANUAL_CALL_CAP.
EBAY_DAILY_LIMIT = 5000
MANUAL_CALL_CAP = EBAY_DAILY_LIMIT - 50
CALL_LOG = DATA_DIR / ".ebay_calls.json"


def call_budget(cfg: dict) -> int:
    try:
        n = int(cfg.get("ebay_daily_call_budget", 4500))
    except (TypeError, ValueError):
        n = 4500
    return max(100, min(EBAY_DAILY_LIMIT - 100, n))


class CallBudget:
    """eBay calls made in the last 24 hours, kept in hourly buckets on disk so
    the count survives closing the app."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._data = None

    def _load(self) -> dict:
        if self._data is None:
            data = {}
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = raw
            except (OSError, ValueError):
                pass
            hours = data.get("hours")
            data["hours"] = ({str(k): int(v) for k, v in hours.items()
                              if str(k).isdigit() and isinstance(v, int)}
                             if isinstance(hours, dict) else {})
            if not isinstance(data.get("scan_cost"), int):
                data["scan_cost"] = 0
            self._data = data
        return self._data

    def _save(self) -> None:
        try:
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self._data), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    @staticmethod
    def _live(hours: dict, now: float) -> dict:
        # a bucket counts until its whole hour is 24 hours old - errs on the
        # side of counting a call for slightly too long, never too short
        return {h: n for h, n in hours.items() if (int(h) + 1) * 3600 > now - 86400}

    def note(self, n: int = 1) -> None:
        with self._lock:
            data, now = self._load(), time.time()
            data["hours"] = self._live(data["hours"], now)
            key = str(int(now // 3600))
            data["hours"][key] = data["hours"].get(key, 0) + n
            self._save()

    def used(self, now: float | None = None) -> int:
        with self._lock:
            return sum(self._live(self._load()["hours"], now or time.time()).values())

    def wait_for(self, needed: int, budget: int, now: float | None = None) -> int:
        """Seconds until `needed` more calls fit inside `budget` (0 = now)."""
        now = now or time.time()
        with self._lock:
            live = self._live(self._load()["hours"], now)
        used = sum(live.values())
        if used + needed <= budget:
            return 0
        for h in sorted(live, key=int):          # oldest hour drops out first
            used -= live[h]
            if used + needed <= budget:
                return max(60, int((int(h) + 1) * 3600 + 86400 - now) + 1)
        return 86400

    @property
    def scan_cost(self) -> int:
        with self._lock:
            return self._load()["scan_cost"]

    def set_scan_cost(self, n: int) -> None:
        with self._lock:
            self._load()["scan_cost"] = int(n)
            self._save()


CALLS = CallBudget(CALL_LOG)


def estimated_scan_cost(cfg: dict) -> int:
    """eBay calls one full scan is likely to make: what the last one really
    made, or - before there has been one - three searches and a market sample
    for every watch that is switched on."""
    sites = cfg.get("sites") or {"ebay": True}
    on = sum(1 for k, d in (("ebay", True), ("ebay_refurbished", True),
                            ("ebay_auctions", True)) if sites.get(k, d))
    if not on:
        return 0
    watches = sum(1 for w in cfg.get("watches", []) if w.get("enabled", True))
    measured = CALLS.scan_cost
    # never below one search per source per watch, so switching more watches
    # on is allowed for straight away rather than after the next scan
    return max(measured, watches * on, 1) if measured else max(watches * (on + 1), 1)


def safe_auto_interval(cfg: dict) -> tuple[int, int]:
    """(seconds actually used between automatic scans, seconds asked for).

    The interval is stretched when the one asked for would spend more than the
    daily budget: 24 hours divided by the number of scans the budget pays for."""
    try:
        asked = max(300, int(cfg.get("poll_interval_minutes", 40)) * 60)
    except (TypeError, ValueError):
        asked = 2400
    cost = estimated_scan_cost(cfg)
    if cost <= 0:
        return asked, asked
    floor = -(-86400 * cost // call_budget(cfg))          # ceiling division
    floor = -(-floor // 60) * 60                          # whole minutes
    return max(asked, floor), asked


def _clock(seconds_from_now: int) -> str:
    return time.strftime("%H:%M", time.localtime(time.time() + seconds_from_now))


class EbayError(RuntimeError):
    """`code` is the HTTP status when there was one. `fatal` means the rest of
    the scan cannot succeed either - bad keys, the daily rate limit, or no
    network - so the scan stops rather than failing the same way 100 times."""

    def __init__(self, message: str, code: int | None = None, fatal: bool = False):
        super().__init__(message)
        self.code = code
        self.fatal = fatal


def is_auth_error(exc: Exception) -> bool:
    """Should this error stop the whole scan? Bad keys, rate limit, no network.

    Decided from the response code, not by searching the message for "403" -
    an item id or offset containing those digits used to abort a scan.
    """
    if getattr(exc, "fatal", False):
        return True
    code = getattr(exc, "code", None)
    if code in (401, 403):
        return True
    text = str(exc).lower()
    return "invalid_client" in text or "unauthorized" in text


def _open(req, timeout, label="eBay"):
    """urlopen with one retry on a dropped connection or DNS blip.

    A second failure is treated as no network at all: without this a scan of
    26 watches x 3 sources sat through ~80 timeouts, unstoppable, with the
    window saying "Scanning..." for the best part of an hour.
    """
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            try:
                return json.loads(raw.decode("utf-8"))
            except ValueError as exc:
                raise EbayError(f"{label} replied with something that wasn't JSON "
                                f"({raw[:80]!r}).") from exc
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt == 2:
                reason = getattr(exc, "reason", exc)
                raise EbayError(f"Network problem reaching {label}: {reason}", fatal=True) from exc
            time.sleep(2)


class EbayClient:
    def __init__(self, client_id: str, client_secret: str, marketplace: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.marketplace = marketplace
        self._token = None
        self._token_expiry = 0.0
        self.call_cap = MANUAL_CALL_CAP     # scan_all lowers this for automatic scans
        self.calls_made = 0
        self._load_cached_token()

    # -- auth ------------------------------------------------------------- #
    def _load_cached_token(self) -> None:
        if not TOKEN_CACHE.exists():
            return
        try:
            data = json.loads(TOKEN_CACHE.read_text(encoding="utf-8"))
            if data.get("client_id") == self.client_id and data.get("expiry", 0) > time.time() + 60:
                self._token = data["token"]
                self._token_expiry = data["expiry"]
        except (ValueError, KeyError, OSError, AttributeError, TypeError):
            pass

    def _fetch_token(self) -> None:
        creds = base64.b64encode(
            f"{self.client_id}:{self.client_secret}".encode("utf-8")
        ).decode("ascii")
        body = urllib.parse.urlencode(
            {"grant_type": "client_credentials", "scope": EBAY_SCOPE}
        ).encode("utf-8")
        req = urllib.request.Request(
            EBAY_OAUTH_URL,
            data=body,
            headers={
                "Authorization": f"Basic {creds}",
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            payload = _open(req, timeout=30)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            raise EbayError(
                f"Could not get an eBay token (HTTP {exc.code}). "
                f"Check the App ID / Cert ID are your *production* keys. "
                f"eBay said: {detail}", code=exc.code, fatal=True,
            ) from exc

        try:
            self._token = payload["access_token"]
        except (KeyError, TypeError) as exc:
            raise EbayError("eBay's token reply had no access_token in it.", fatal=True) from exc
        self._token_expiry = time.time() + int(payload.get("expires_in", 7200))
        try:
            TOKEN_CACHE.write_text(
                json.dumps(
                    {
                        "client_id": self.client_id,
                        "token": self._token,
                        "expiry": self._token_expiry,
                    }
                ),
                encoding="utf-8",
            )
            os.chmod(TOKEN_CACHE, 0o600)
        except OSError:
            pass

    def token(self) -> str:
        if not self._token or time.time() > self._token_expiry - 60:
            self._fetch_token()
        return self._token

    # -- search ----------------------------------------------------------- #
    def search(self, query: str, filters: list[str], limit: int = 100,
               sort: str | None = None, category_ids: list[str] | None = None,
               epid: str = "") -> list[dict]:
        """Return a list of itemSummaries. Pages automatically up to `limit`.
        With `epid` (eBay's catalogue id for one product) the search is for
        listings of that product; eBay does not allow keywords alongside it."""
        collected: list[dict] = []
        offset = 0
        page_size = min(200, limit)
        refreshed_token = False

        while len(collected) < limit:
            params = {
                "limit": str(min(page_size, limit - len(collected))),
                "offset": str(offset),
            }
            if epid:
                params["epid"] = str(epid)
            else:
                params["q"] = query
            if filters:
                params["filter"] = ",".join(filters)
            if sort:
                params["sort"] = sort
            if category_ids and not epid:
                params["category_ids"] = ",".join(category_ids)

            url = f"{EBAY_BROWSE_URL}?{urllib.parse.urlencode(params)}"
            req = urllib.request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {self.token()}",
                    "X-EBAY-C-MARKETPLACE-ID": self.marketplace,
                    "X-EBAY-C-ENDUSERCTX": "contextualLocation=country=GB",
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                },
            )
            used = CALLS.used()
            if used >= self.call_cap:
                wait = CALLS.wait_for(1, self.call_cap)
                raise EbayError(
                    f"Paused to stay inside eBay's daily allowance - {used:,} of its "
                    f"{EBAY_DAILY_LIMIT:,} calls used in the last 24 hours. "
                    f"Scanning can carry on from about {_clock(wait)}.",
                    code=429, fatal=True)
            CALLS.note()
            self.calls_made += 1
            try:
                payload = _open(req, timeout=45)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:400]
                if exc.code == 429:
                    # The limit is per day, so the rest of the scan would only
                    # fail the same way - stop here and let auto try later.
                    raise EbayError("eBay rate limit hit - back off and try later.",
                                    code=429, fatal=True) from exc
                if exc.code == 401 and not refreshed_token:
                    # A cached token eBay no longer accepts. Fetch a fresh one
                    # and retry this page once before blaming the keys.
                    self._token = None
                    refreshed_token = True
                    continue
                raise EbayError(f"eBay search failed (HTTP {exc.code}): {detail}",
                                code=exc.code) from exc

            items = payload.get("itemSummaries") or []
            collected.extend(items)
            total = int(payload.get("total", 0))
            offset += len(items)
            if not items or offset >= total:
                break
            time.sleep(0.3)  # be polite

        return collected[:limit]


EBAY_QUERY_MAX = 100        # eBay's limit on the length of q


def ebay_queries(query: str) -> list[str]:
    """A watch query as eBay's API wants it.

    A watch is written "thinkpad t480 OR thinkpad t490". eBay's search box on
    the website reads OR; its API does not - there a space means AND and "or"
    is one more word to find, so the query above matches nothing. The API's
    own form for alternatives is brackets and commas: "(thinkpad t480,
    thinkpad t490)". Alternatives that will not fit in one query of
    EBAY_QUERY_MAX characters are spread over as many as it takes.
    """
    alts = []
    for part in re.split(r"\s+OR\s+", query or "", flags=re.I):
        part = re.sub(r"[(),]", " ", part)
        part = re.sub(r"\s+", " ", part).strip()
        if part and part.lower() not in (a.lower() for a in alts):
            alts.append(part[:EBAY_QUERY_MAX - 2])
    if len(alts) <= 1:
        return alts
    out, group = [], []
    for alt in alts:
        if group and len("(" + ", ".join(group + [alt]) + ")") > EBAY_QUERY_MAX:
            out.append(group)
            group = []
        group.append(alt)
    out.append(group)
    return ["(" + ", ".join(g) + ")" if len(g) > 1 else g[0] for g in out]


def ebay_search(client, query: str, filters: list[str], *, limit: int = 100,
                sort: str | None = None, category_ids: list[str] | None = None) -> list[dict]:
    """client.search() for a watch query, alternatives and all. One call
    unless the alternatives are too long for one query."""
    found, seen = [], set()
    for q in ebay_queries(query):
        for item in client.search(q, filters, limit=limit, sort=sort, category_ids=category_ids):
            key = item.get("itemId") or id(item)
            if key not in seen:
                seen.add(key)
                found.append(item)
    return found


# --------------------------------------------------------------------------- #
# normalising + filtering
# --------------------------------------------------------------------------- #

def biggest_image(url: str) -> str:
    """
    eBay hands back a small thumbnail (s-l140 / s-l225). The same URL with a
    larger size code returns a proper picture, which is what we want on screen.
    """
    if not url:
        return ""
    return re.sub(r"/s-l\d+\.(jpg|jpeg|png|webp)", r"/s-l500.\1", url, flags=re.I)


def normalise(item: dict, *, use_bid: bool = False) -> dict:
    price = money((item.get("price") or {}).get("value"))
    currency = (item.get("price") or {}).get("currency", "GBP")

    # On an auction, `price` is the start price - what matters is the bid so far.
    # Only the auction scan asks for that (use_bid): a Buy It Now search also
    # returns auctions that carry a Buy It Now price, and there `price` is what
    # it actually costs - the current bid would make it look like a steal.
    bid = item.get("currentBidPrice") or {}
    bid_count = int(item.get("bidCount") or 0)
    is_auction = "AUCTION" in (item.get("buyingOptions") or [])
    if use_bid and is_auction and bid.get("value") is not None:
        price = money(bid["value"])
        currency = bid.get("currency", currency)

    shipping = 0.0
    free_shipping = False
    for opt in item.get("shippingOptions") or []:
        cost = (opt.get("shippingCost") or {}).get("value")
        if cost is not None:
            shipping = money(cost)
            free_shipping = shipping == 0.0
            break

    seller = item.get("seller") or {}
    image = (item.get("image") or {}).get("imageUrl") or ""
    if not image:
        thumbs = item.get("thumbnailImages") or []
        image = thumbs[0].get("imageUrl", "") if thumbs else ""
    image = biggest_image(image)

    loc = item.get("itemLocation") or {}
    country = (loc.get("country") or "").upper()
    location = ", ".join(
        p for p in [loc.get("city"), loc.get("postalCode"), loc.get("country")] if p
    )

    return {
        "country": country,
        "bid_count": bid_count,
        "is_auction": is_auction,
        "ends": item.get("itemEndDate", "") or "",
        "item_id": item.get("itemId", ""),
        "epid": str(item.get("epid") or ""),
        "title": (item.get("title") or "").strip(),
        "price": price,
        "shipping": shipping,
        "total": round(price + shipping, 2),
        "currency": currency,
        "free_shipping": free_shipping,
        "condition": item.get("condition") or "Unspecified",
        "url": item.get("itemWebUrl", ""),
        "image": image,
        "seller_name": seller.get("username", ""),
        "seller_pct": money(seller.get("feedbackPercentage") or 0),
        "seller_score": int(seller.get("feedbackScore") or 0),
        "location": location,
        "buying_options": ",".join(item.get("buyingOptions") or []),
        "categories": ",".join(
            c.get("categoryName", "") for c in (item.get("categories") or [])
        ),
    }


@lru_cache(maxsize=4096)
def _word_re(term: str, suffix: str = "") -> re.Pattern:
    """The whole-word pattern for a term, compiled once. These run for every
    exclude/working/import term against every listing, so going through
    re's own cache lookup each time was the bulk of the filtering cost."""
    return re.compile(r"(?<![a-z0-9])" + re.escape(term) + suffix + r"(?![a-z0-9])")


def global_excludes(cfg: dict) -> list[str]:
    """The words that rule a listing out whatever the watch."""
    # The shipped accessory words always apply, on top of any saved list: a
    # config.json written by an earlier version carries its own copy, which
    # would otherwise hide every word added since.
    terms = list(cfg["global_exclude_terms"])
    for term in list(cfg.get("accessory_terms") or []) + DEFAULT_CONFIG["accessory_terms"]:
        if term not in terms:
            terms.append(term)
    return terms


def title_blocked(title: str, excludes: list[str]) -> str | None:
    """Return the offending term if the title trips an exclusion."""
    low = f" {title.lower()} "
    for term in excludes:
        t = term.lower().strip()
        if not t:
            continue
        if _word_re(t).search(low):
            return term
    return None


def title_has_all(title: str, required: list[str]) -> bool:
    """Every required term appears as a whole word. A plain substring test let
    "tb" pass on "portable" and "ssd" on nothing useful - whole words only."""
    low = f" {title.lower()} "
    for term in required:
        t = term.lower().strip()
        if not t:
            continue
        if not _word_re(t).search(low):
            return False
    return True


def _says(text: str, word: str) -> bool:
    """`word` appears in `text` as a whole word, plural allowed."""
    return bool(_word_re(word, r"(?:s|es)?").search(text))


def is_relevant(rec: dict, watch: dict) -> bool:
    """Does this listing actually name what the watch is looking for?

    eBay's keyword search is strict, so its results are taken as read. The
    shops' searches are not: they match loosely and on part-words, so
    "ray-ban" brings back "Sport Band" watch straps and "Band of Brothers",
    and a query that matches nothing still returns a page of something. A
    shop listing is only kept if its name (plus its brand, which CeX leaves
    out of the name) contains every word of one of the watch's search
    alternatives, or every word of its market baseline query.
    """
    specs = rec.get("specs")
    brand = specs.get("brand", "") if isinstance(specs, dict) else str(specs or "")
    hay = f" {rec.get('title', '')} {brand} ".lower()
    queries = (cex_queries(watch.get("query") or "") + cex_queries(watch.get("baseline_query") or "")
               + cex_queries(watch.get("hunt_query") or ""))
    for q in queries:
        words = q.lower().split()
        if words and all(_says(hay, w) for w in words):
            return True
    return False


# --------------------------------------------------------------------------- #
# specs: brand, CPU, RAM, storage
# --------------------------------------------------------------------------- #
#
# A watch can ask for a minimum RAM or storage, a CPU family and a brand. eBay
# titles are the only source of that for eBay listings, so they are parsed;
# CeX hands the same facts over as structured attributes, so nothing is
# guessed there. A listing that simply doesn't state a spec is "unknown", and
# the watch decides whether unknowns are kept (flagged "spec unclear") or
# dropped - "specs_required".

SPEC_FIELDS = ("brands", "cpus", "min_ram_gb", "min_storage_gb")

_SIZE_RE = re.compile(r"(?<![a-z0-9])(\d+(?:\.\d+)?)\s*(gb|tb)(?![a-z0-9])", re.I)
_LABEL_RE = re.compile(r"(?<![a-z0-9])(ram|ddr[345]l?|lpddr[345]x?|memory|unified|"
                       r"ssd|hdd|nvme|storage|emmc|hard\s*drive|m\.2|sata|flash)(?![a-z0-9])", re.I)
_RAM_LABELS = {"ram", "memory", "unified"}     # anything starting ddr/lpddr is RAM too
_SEPARATOR_RE = re.compile(r"[,/|;()\-]")


def parse_specs(title: str) -> dict:
    """Pull RAM and storage sizes (GB) out of a title where they are stated.

    Every size ("16GB", "1TB") is found, then every label word (RAM, SSD...)
    is given to the nearest size: the one before it, unless a separator sits
    between them or the label ends in a colon, in which case the one after
    ("16GB RAM, 512GB SSD" and "RAM: 16GB, SSD: 512GB" both read correctly).
    Unlabelled sizes fall back to plausibility: two of them means the smaller
    is RAM and the larger storage; one on its own is storage if it is 120GB+
    or the item is a phone or tablet, otherwise RAM. Returns {} when unsure.
    """
    low = title.lower()
    sizes = [(m.start(), m.end(),
              float(m.group(1)) * (1024 if m.group(2).lower() == "tb" else 1))
             for m in _SIZE_RE.finditer(low)]
    if not sizes:
        return {}
    kinds = [None] * len(sizes)

    for lm in _LABEL_RE.finditer(low):
        word = lm.group(1).lower()
        kind = "ram" if (word in _RAM_LABELS or word.startswith(("ddr", "lpddr"))) else "storage"
        before = [i for i, (s, e, _) in enumerate(sizes) if e <= lm.start()]
        after = [i for i, (s, e, _) in enumerate(sizes) if s >= lm.end()]
        target = None
        if before:
            gap = low[sizes[before[-1]][1]:lm.start()]
            prefix_style = _SEPARATOR_RE.search(gap) or low[lm.end():lm.end() + 1] == ":"
            if not (prefix_style and after):
                target = before[-1]
        if target is None and after:
            target = after[0]
        if target is not None and kinds[target] is None:
            kinds[target] = kind

    ram = [v for (s, e, v), k in zip(sizes, kinds) if k == "ram"]
    sto = [v for (s, e, v), k in zip(sizes, kinds) if k == "storage"]
    free = [v for (s, e, v), k in zip(sizes, kinds) if k is None]

    # Sanity: nothing consumer-grade has more than 128GB of RAM. Two "RAM"
    # values with no storage means the second label was really the drive.
    if len(ram) >= 2 and not sto:
        sto.append(max(ram)); ram.remove(max(ram))
    ram_ok = [v for v in ram if v <= 128]
    sto += [v for v in ram if v > 128]
    ram = ram_ok

    out = {}
    if ram:
        out["ram_gb"] = max(ram)
    if sto:
        out["storage_gb"] = max(sto)
    if free:
        handheld = any(w in low for w in ("iphone", "ipad", "galaxy tab", "tablet", "pixel",
                                          "phone", "kindle", "switch", "steam deck"))
        if len(free) >= 2 and "ram_gb" not in out and "storage_gb" not in out:
            out["ram_gb"], out["storage_gb"] = min(free), max(free)
        elif "storage_gb" not in out and (max(free) >= 120 or handheld):
            out["storage_gb"] = max(free)
        elif "ram_gb" not in out and max(free) <= 128:
            out["ram_gb"] = max(free)
    return out


def _listed(value) -> list[str]:
    """Accept a list or a comma-separated string; return clean lowercase terms."""
    if isinstance(value, str):
        value = value.split(",")
    return [str(v).strip().lower() for v in (value or []) if str(v).strip()]


def spec_check(rec: dict, watch: dict) -> tuple[bool, str, bool]:
    """
    Does this listing meet the watch's spec fields?

    Returns (ok, reason, unclear). `unclear` is True when a requested spec
    wasn't stated at all - the watch's `specs_required` decides whether that
    is a rejection or just a flag.
    """
    specs = dict(rec.get("specs") or {})
    title = rec.get("title", "")
    for key in ("ram_gb", "storage_gb"):
        if key not in specs:
            specs.update({k: v for k, v in parse_specs(title).items() if k not in specs})
            break
    rec["specs"] = specs
    required = bool(watch.get("specs_required"))
    unclear = False

    brands = _listed(watch.get("brands"))
    if brands:
        stated = (specs.get("brand") or "").lower()
        if stated:
            if not any(b == stated or b in stated for b in brands):
                return False, f"brand is {stated}", False
        elif not any(title_has_all(title, [b]) for b in brands):
            return False, f"not one of: {', '.join(brands)}", False

    cpus = _listed(watch.get("cpus"))
    if cpus:
        stated = (specs.get("cpu") or "").lower()
        hay = f"{stated} {title}"
        if not any(title_has_all(hay, [c]) for c in cpus):
            if stated or _cpu_mentioned(title):
                return False, "cpu not in list", False
            if required:
                return False, "cpu not stated", True
            unclear = True

    for key, label in (("min_ram_gb", "RAM"), ("min_storage_gb", "storage")):
        want = watch.get(key)
        if not want:
            continue
        try:
            want = float(want)
        except (TypeError, ValueError):
            continue
        have = specs.get(key.replace("min_", ""))
        if have is None:
            if required:
                return False, f"{label} not stated", True
            unclear = True
            continue
        if have < want:
            return False, f"{label} {have:g}GB < {want:g}GB", False

    return True, "", unclear


_CPU_RE = re.compile(r"(?<![a-z0-9])(i[3579]|ryzen|celeron|pentium|athlon|core\s*2|xeon|"
                     r"m[1-4]|snapdragon|apple\s+m[1-4]|atom)(?![a-z])", re.I)


def _cpu_mentioned(title: str) -> bool:
    return bool(_CPU_RE.search(title))


def specs_summary(specs: dict) -> str:
    """One short line for the row: 'Apple · i5 · 8GB · 256GB'."""
    if not specs:
        return ""
    bits = []
    if specs.get("brand"):
        bits.append(str(specs["brand"]))
    if specs.get("cpu"):
        bits.append(str(specs["cpu"]))
    for key in ("ram_gb", "storage_gb"):
        v = specs.get(key)
        if v:
            bits.append(f"{v / 1024:g}TB" if v >= 1024 and v % 512 == 0 else f"{v:g}GB")
    return " · ".join(bits)


# Whole words only. "un" as a prefix used to be in here, which meant "Arduino
# Uno fully working" read as a negation - the word before ended in "no".
NEGATORS = {
    "not", "non", "no", "never", "without", "nothing", "isnt", "isn't",
    "doesnt", "doesn't", "wasnt", "wasn't", "barely", "hardly", "stopped",
    "ceased", "needs", "requires", "untested", "unknown",
}

# How many words before a claim get checked for a negation. Three covers
# "not in working order" and "never been in working order" without reaching
# back so far that an unrelated earlier word poisons it.
NEGATION_LOOKBACK_WORDS = 3

WORD_RE = re.compile(r"[a-z0-9']+")

# These take an object of their own ("no box", "without charger", "no issues"),
# so they only negate a claim they sit directly in front of - or "no longer".
# Otherwise "no box, fully working" was thrown out as "no fully working".
_OBJECT_NEGATORS = {"no", "without", "nothing"}


# These describe how little something has been used ("hardly used", "never
# dropped"), so they only negate a claim they sit directly in front of
# ("barely working") - or "never been in working order".
_ADVERB_NEGATORS = {"hardly", "barely", "never"}

# A negation never reaches across a clause break: "Never dropped, fully
# working" or "Seller is not responsible. Works perfectly" are not negated.
# A hyphen only counts with space around it, so "non-functional" still reads
# as "non functional".
_CLAUSE_BREAK_RE = re.compile(r"[,.;:!|/()\u2013\u2014]|\s-+\s|\s-+$|^-+\s")


def _preceding_words(low: str, start: int) -> list[str]:
    """The few words before a claim, stopping at the start of its clause."""
    before = low[:start]
    breaks = list(_CLAUSE_BREAK_RE.finditer(before))
    if breaks:
        before = before[breaks[-1].end():]
    return WORD_RE.findall(before)[-NEGATION_LOOKBACK_WORDS:]


def _negator_in(preceding: list[str]) -> str | None:
    for i, w in enumerate(preceding):
        if w not in NEGATORS:
            continue
        last = i == len(preceding) - 1
        nxt = preceding[i + 1] if not last else ""
        if w in _OBJECT_NEGATORS and not last and nxt != "longer":
            continue
        if w in _ADVERB_NEGATORS and not last and not (w == "never" and nxt == "been"):
            continue
        return w
    return None


def has_working_evidence(title: str, working_terms: list[str]) -> str | None:
    """
    Find a phrase in the title that positively claims the item works.

    Every match is checked against the words immediately before it, so
    "non functional", "not in working order" and "never been in working order"
    are all correctly read as the opposite of a working claim.
    """
    low = title.lower()
    for term in working_terms:
        t = term.lower().strip()
        if not t:
            continue
        for match in _word_re(t).finditer(low):
            preceding = _preceding_words(low, match.start())
            if not _negator_in(preceding):
                return term
    return None


def has_negated_working_claim(title: str, working_terms: list[str]) -> str | None:
    """
    The mirror image: a working phrase that IS negated.

    "non functional" and "not in working order" are statements that the thing is
    broken, so they should be thrown out rather than merely left unproven.
    """
    low = title.lower()
    for term in working_terms:
        t = term.lower().strip()
        if not t:
            continue
        for match in _word_re(t).finditer(low):
            preceding = _preceding_words(low, match.start())
            hit = _negator_in(preceding)
            if hit and hit not in ("needs", "requires"):  # "needs charger" isn't a fault
                return f"{hit} {term}"
    return None


def assess_quality(rec: dict, watch: dict, cfg: dict, excludes: list[str]) -> tuple[str, str]:
    """
    Decide whether a listing is a working item.

    Returns (verdict, reason) where verdict is one of:
      "working" - condition or title positively says it functions
      "unsure"  - nothing says it's broken, but nothing says it works either
      "reject"  - eBay condition or the title says it's broken / not the item
    """
    title = rec["title"]
    cond = (rec["condition"] or "").strip().lower()

    banned = [c.lower() for c in cfg.get("banned_conditions", [])]
    if cond in banned or "not working" in cond or "for parts" in cond:
        return "reject", f"eBay condition is '{rec['condition']}'"

    hit = title_blocked(title, excludes)
    if hit:
        return "reject", f"title says '{hit}'"

    negated = has_negated_working_claim(title, cfg.get("working_terms", []))
    if negated:
        return "reject", f"title says '{negated}'"

    trusted = [c.lower() for c in cfg.get("trusted_conditions", [])]
    if cond in trusted:
        return "working", f"condition '{rec['condition']}'"

    phrase = has_working_evidence(title, cfg.get("working_terms", []))
    if phrase:
        return "working", f"title says '{phrase}'"

    return "unsure", "no condition claim either way"


def quality_allows(verdict: str, mode: str) -> bool:
    if verdict == "reject":
        return False
    if mode == "strict":
        return verdict == "working"
    if mode == "loose":
        return True
    return verdict in ("working", "unsure")  # balanced


# eBay's search filter for condition. Its `conditions` filter only knows NEW,
# USED and UNSPECIFIED; anything else in it (SELLER_REFURBISHED, the graded
# refurbished names) is not a value it accepts, and until 2.9 that is what
# every watch sent - so the filter did nothing, searches came back full of
# brand-new accessories, and almost none of it survived the checks. The
# numbered `conditionIds` filter covers every condition, so that is what goes.
CONDITION_IDS = {
    "NEW": (1000, 1500),                    # new; new other / open box
    "OPEN_BOX": (1500,),
    "CERTIFIED_REFURBISHED": (2000,),
    "EXCELLENT_REFURBISHED": (2010,),
    "VERY_GOOD_REFURBISHED": (2020,),
    "GOOD_REFURBISHED": (2030,),
    "SELLER_REFURBISHED": (2500,),
    "LIKE_NEW": (2750,),
    "USED": (3000, 4000, 5000, 6000),       # used; very good; good; acceptable
    "UNSPECIFIED": (),
}


def condition_filter(conditions) -> str:
    """The `conditionIds:{...}` filter for a watch's condition names, or ""
    when there are none (or none that are known) - no filter at all."""
    ids: list[int] = []
    for name in conditions or []:
        text = str(name).strip().upper()
        found = CONDITION_IDS.get(text) or ((int(text),) if text.isdigit() else ())
        ids.extend(i for i in found if i not in ids)
    return "conditionIds:{" + "|".join(str(i) for i in sorted(ids)) + "}" if ids else ""


def build_filters(watch: dict, cfg: dict, *, for_baseline: bool) -> list[str]:
    currency = cfg["currency"]
    filters = ["buyingOptions:{FIXED_PRICE}"]

    cond = condition_filter(watch.get("conditions"))
    if cond:
        filters.append(cond)

    # eBay wants an explicit two-sided range, so always give it one.
    if for_baseline:
        # The market sample deliberately ignores the bargain cap - we want the
        # normal going rate, which sits well above what we're hunting for.
        lo = watch.get("baseline_min_price", 1)
        hi = watch.get("baseline_max_price") or (
            int(watch.get("max_price", 100)) * 20
        )
        filters.append(f"price:[{lo}..{hi}]")
    else:
        floor = watch.get("min_price", 1)
        cap = watch.get("max_price") or 100000
        filters.append(f"price:[{floor}..{cap}]")
    filters.append(f"priceCurrency:{currency}")

    # UK-only, always. Item must physically be in Great Britain and deliverable
    # here - this is what keeps import duty, VAT handling fees and customs out
    # of it. There is deliberately no per-watch override.
    filters.append("itemLocationCountry:GB")
    filters.append("deliveryCountry:GB")
    return filters


# Titles that give away an overseas seller using a UK-looking listing.
IMPORT_TELLS = [
    "import", "imported", "customs", "duty free", "ships from china",
    "ship from china", "from china", "from usa", "from the usa", "from hong kong",
    "us seller", "china post", "aliexpress", "japan import", "jp import",
    "us plug", "eu plug", "us version", "japanese version", "110v", "120v",
    "no uk plug", "adapter needed",
]


def uk_ok(rec: dict, cfg: dict) -> tuple[bool, str]:
    """Second line of defence against anything that would attract import fees."""
    country = rec.get("country", "")
    if country and country != "GB":
        return False, f"item is located in {country}"
    tell = title_blocked(rec["title"], cfg.get("import_tells", IMPORT_TELLS))
    if tell:
        return False, f"title suggests an import ('{tell}')"
    return True, ""


# --------------------------------------------------------------------------- #
# storage
# --------------------------------------------------------------------------- #

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    item_id       TEXT PRIMARY KEY,
    watch         TEXT NOT NULL,
    grp           TEXT,
    source        TEXT,
    country       TEXT,
    title         TEXT,
    price         REAL,
    shipping      REAL,
    total         REAL,
    currency      TEXT,
    free_shipping INTEGER,
    condition     TEXT,
    url           TEXT,
    image         TEXT,
    seller_name   TEXT,
    seller_pct    REAL,
    seller_score  INTEGER,
    location      TEXT,
    baseline      REAL,
    market_min    REAL,
    market_max    REAL,
    market_n      INTEGER,
    market_src    TEXT,
    discount_pct  REAL,
    first_seen    TEXT,
    last_seen     TEXT,
    is_live       INTEGER DEFAULT 1,
    flags         TEXT,
    bid_count     INTEGER DEFAULT 0,
    ends          TEXT,
    quality       TEXT,
    quality_why   TEXT,
    specs         TEXT,
    market_kind   TEXT,
    model_key     TEXT,
    model_label   TEXT,
    model_ref     TEXT
);
CREATE TABLE IF NOT EXISTS baselines (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    watch     TEXT NOT NULL,
    ts        TEXT NOT NULL,
    median    REAL,
    sample_n  INTEGER,
    p10       REAL,
    p90       REAL,
    mean      REAL,
    lo        REAL,
    hi        REAL,
    sources   TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL,
    watches   INTEGER,
    scanned   INTEGER,
    new_hits  INTEGER,
    note      TEXT
);
CREATE INDEX IF NOT EXISTS idx_items_watch ON items(watch);
CREATE INDEX IF NOT EXISTS idx_baselines_watch ON baselines(watch, ts);
"""


# Columns added after the first release. CREATE TABLE IF NOT EXISTS does nothing
# to a table that already exists, so an upgraded install would otherwise fail on
# every insert with "table items has no column named ...".
MIGRATIONS = {
    "items": [
        ("grp", "TEXT"),
        ("source", "TEXT"),
        ("country", "TEXT"),
        ("quality", "TEXT"),
        ("quality_why", "TEXT"),
        ("flags", "TEXT"),
        ("is_live", "INTEGER DEFAULT 1"),
        ("bid_count", "INTEGER DEFAULT 0"),
        ("ends", "TEXT"),
        ("specs", "TEXT"),
        ("market_min", "REAL"),
        ("market_max", "REAL"),
        ("market_n", "INTEGER"),
        ("market_src", "TEXT"),
        # 2.9: which market price the row was scored against ("model" for the
        # like-for-like price of its own model, empty for the watch's
        # average), and the model read off its title. model_key has no
        # default on purpose: NULL marks a row from before 2.9 that
        # pricing.backfill_model_keys() has not read yet.
        ("market_kind", "TEXT"),
        ("model_key", "TEXT"),
        ("model_label", "TEXT"),
        ("model_ref", "TEXT"),
    ],
    # 2.6: the market price became an average with its low and high, pooled
    # from several sources. Rows written before that have no `mean` and are
    # treated as expired, so the first scan after upgrading refreshes them.
    "baselines": [
        ("mean", "REAL"),
        ("lo", "REAL"),
        ("hi", "REAL"),
        ("sources", "TEXT"),
    ],
}


def migrate(conn: sqlite3.Connection) -> None:
    for table, columns in MIGRATIONS.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not existing:
            continue  # table is brand new, SCHEMA already made it correctly
        for name, decl in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                log(f"Database upgraded: added {table}.{name}")
    conn.commit()


def open_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    migrate(conn)
    conn.execute("UPDATE items SET source=? WHERE source='eBay'", (EBAY_BIN,))
    conn.commit()
    from . import pricing
    conn.executescript(pricing.SCHEMA)
    pricing.backfill_model_keys(conn)
    return conn


# Market rows written by "Load demo data" start with this in `sources`. They
# share the real watch names (so the chart has something to draw) but must
# never be scored against: latest_market skips them and Clear removes them.
DEMO_MARKET_TAG = "demo"


def latest_market(conn: sqlite3.Connection, watch: str, max_age_hours: float,
                  not_before: str = "") -> dict | None:
    """The saved market price for a watch, if it is fresh enough:
    {"avg", "lo", "hi", "n", "sources"}. `not_before` is the moment the
    market sources were last changed - anything sampled before it is stale."""
    row = conn.execute(
        "SELECT mean, lo, hi, sample_n, sources, ts FROM baselines "
        "WHERE watch=? AND COALESCE(sources, '') NOT LIKE ? ORDER BY id DESC LIMIT 1",
        (watch, DEMO_MARKET_TAG + "%"),
    ).fetchone()
    if not row or not row["mean"]:
        return None                     # nothing yet, or a pre-2.6 median-only row
    taken = datetime.fromisoformat(row["ts"])
    age = (datetime.now(timezone.utc) - taken).total_seconds() / 3600
    if age > max_age_hours:
        return None
    if not_before:
        try:
            if taken < datetime.fromisoformat(not_before):
                return None
        except (TypeError, ValueError):
            pass
    return {"avg": row["mean"], "lo": row["lo"] or 0.0, "hi": row["hi"] or 0.0,
            "n": row["sample_n"] or 0, "sources": row["sources"] or ""}


def latest_baseline(conn: sqlite3.Connection, watch: str, max_age_hours: float):
    """Just the average, for callers that only want the one number."""
    market = latest_market(conn, watch, max_age_hours)
    return market["avg"] if market else None


def save_market(conn, watch: str, stats: dict, sources: str, ts: str = "") -> None:
    conn.execute(
        "INSERT INTO baselines (watch, ts, median, sample_n, p10, p90, mean, lo, hi, sources) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (watch, ts or now_utc(), stats["median"], stats["n"], stats["p10"], stats["p90"],
         stats["avg"], stats["lo"], stats["hi"], sources),
    )
    conn.commit()


def upsert_item(conn, rec: dict) -> bool | None:
    """Insert or update. Returns True if this is a brand-new hit, False if an
    existing row was updated, and None if the row was left alone because
    another watch already holds the listing."""
    from . import pricing
    existing = conn.execute(
        "SELECT item_id, total, watch, is_live, first_seen FROM items WHERE item_id=?",
        (rec["item_id"],)
    ).fetchone()
    ts = now_utc()
    key = pricing.model_key(rec.get("title", "")) or {}
    model = (rec.get("market_kind", ""), key.get("core", ""),
             rec.get("model_label") or key.get("label", ""), rec.get("model_ref", ""))
    if existing and existing["is_live"] and existing["watch"] and existing["watch"] != rec["watch"]:
        # Another watch already holds this listing. Leave its row alone:
        # writing this watch's market price over it is how a strap filed under
        # one watch ended up scored against a different watch's average.
        return None
    if existing:
        conn.execute(
            """UPDATE items SET title=?, price=?, shipping=?, total=?, condition=?,
               seller_pct=?, seller_score=?, baseline=?, discount_pct=?, last_seen=?,
               is_live=1, flags=?, quality=?, quality_why=?, url=?, image=?,
               bid_count=?, ends=?, specs=?, market_min=?, market_max=?, market_n=?,
               market_src=?, watch=?, grp=?, source=?, market_kind=?, model_key=?,
               model_label=?, model_ref=? WHERE item_id=?""",
            (rec["title"], rec["price"], rec["shipping"], rec["total"], rec["condition"],
             rec["seller_pct"], rec["seller_score"], rec["baseline"], rec["discount_pct"],
             ts, rec["flags"], rec.get("quality", ""), rec.get("quality_why", ""),
             rec["url"], rec["image"], int(rec.get("bid_count") or 0),
             rec.get("ends", ""), specs_summary(rec.get("specs") or {}),
             rec.get("market_min") or 0.0, rec.get("market_max") or 0.0,
             int(rec.get("market_n") or 0), rec.get("market_src", ""),
             rec["watch"], rec.get("group", "Other"), rec.get("source", EBAY_BIN),
             *model, rec["item_id"]),
        )
        pricing.note_price(conn, rec["item_id"], rec["total"], was=existing["total"],
                           first_seen=existing["first_seen"] or "", ts=ts)
        return False

    conn.execute(
        """INSERT INTO items (item_id, watch, grp, source, country, title, price,
           shipping, total, currency, free_shipping, condition, url, image,
           seller_name, seller_pct, seller_score, location, baseline, discount_pct,
           first_seen, last_seen, is_live, flags, quality, quality_why,
           bid_count, ends, specs, market_min, market_max, market_n, market_src,
           market_kind, model_key, model_label, model_ref)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (rec["item_id"], rec["watch"], rec.get("group", "Other"),
         rec.get("source", EBAY_BIN), rec.get("country", "GB"), rec["title"], rec["price"], rec["shipping"],
         rec["total"], rec["currency"], int(rec["free_shipping"]), rec["condition"],
         rec["url"], rec["image"], rec["seller_name"], rec["seller_pct"],
         rec["seller_score"], rec["location"], rec["baseline"], rec["discount_pct"],
         ts, ts, rec["flags"], rec.get("quality", ""), rec.get("quality_why", ""),
         int(rec.get("bid_count") or 0), rec.get("ends", ""),
         specs_summary(rec.get("specs") or {}),
         rec.get("market_min") or 0.0, rec.get("market_max") or 0.0,
         int(rec.get("market_n") or 0), rec.get("market_src", ""), *model),
    )
    pricing.note_price(conn, rec["item_id"], rec["total"], ts=ts)
    return True


# --------------------------------------------------------------------------- #
# scanning
# --------------------------------------------------------------------------- #

# Where a market price can be sampled from: config key -> label. eBay needs API
# keys; the others answer a plain request.
MARKET_LABELS = {
    "ebay": "eBay",
    "cex": "CeX",
    "backmarket": "Back Market",
    "musicmagpie": "musicMagpie",
    "cashconverters": "Cash Converters",
    "reboxed": "Reboxed",
    "hoxtonmacs": "Hoxton Macs",
    "ur": "UR",
    "stockmustgo": "Stock Must Go",
    "theioutlet": "The iOutlet",
    "cashgenerator": "Cash Generator",
    "harrisoncameras": "Harrison Cameras",
}

# A listing priced under a quarter or over four times the middle of the sample
# is not the same thing (a charger, a case, a job lot, a maxed-out workstation)
# and is left out before anything is averaged.
MARKET_FAR_LOW = 0.25
MARKET_FAR_HIGH = 4.0


def _market_core(pairs: list[tuple[float, str]]) -> tuple[list, list]:
    """(everything plausible, the part that gets averaged) from (price, source)
    pairs: far-off prices dropped, then the top and bottom tenth trimmed."""
    pairs = sorted((p for p in pairs if p[0] > 0), key=lambda p: p[0])
    if not pairs:
        return [], []
    mid = statistics.median(p[0] for p in pairs)
    pairs = [p for p in pairs if mid * MARKET_FAR_LOW <= p[0] <= mid * MARKET_FAR_HIGH]
    # Trim the same number off each end - trimming one end only would drag the
    # average towards the other. Under ten listings nothing is trimmed.
    k = int(len(pairs) * 0.10)
    return pairs, (pairs[k:len(pairs) - k] if k else pairs)


def market_stats(values) -> dict | None:
    """The market price from a list of comparable asking prices.

    avg  - the mean of the sample once far-off prices and the top and bottom
           tenth are gone. This is what "under market" is measured against.
           Under ten listings nothing can be trimmed, so the median is used
           instead - one dear outlier in seven would otherwise lift the mean.
    lo   - the cheapest listing left in that sample.
    hi   - the dearest listing left in that sample.
    """
    pairs, core = _market_core([(float(v), "") for v in values])
    if not core:
        return None
    vals = [p[0] for p in pairs]
    prices = [p[0] for p in core]
    return {
        "avg": round(statistics.fmean(prices) if len(prices) >= 10
                     else statistics.median(prices), 2),
        "lo": round(prices[0], 2),
        "hi": round(prices[-1], 2),
        "median": round(statistics.median(prices), 2),
        "p10": round(vals[int((len(vals) - 1) * 0.10)], 2),
        "p90": round(vals[int((len(vals) - 1) * 0.90)], 2),
        "n": len(prices),
    }


def trimmed_stats(values: list[float]):
    """Kept for anything still calling it: (median, p10, p90, n)."""
    st = market_stats(values)
    return (st["median"], st["p10"], st["p90"], st["n"]) if st else (0.0, 0.0, 0.0, 0)


def market_range(watch: dict) -> tuple[int, int]:
    """The price window a market sample is taken from. It deliberately ignores
    the bargain cap - the going rate sits well above what is being hunted."""
    lo = int(watch.get("baseline_min_price", 1) or 1)
    hi = int(watch.get("baseline_max_price") or int(watch.get("max_price", 100) or 100) * 20)
    return lo, hi


def _comparable(rec: dict, watch: dict, cfg: dict, excludes: list[str], required: list[str]) -> bool:
    """Is this listing a fair comparison for the watch? The market price must
    reflect working, UK-based examples of the right thing only - broken units,
    imports, accessories and the wrong spec would all drag it somewhere false."""
    if not uk_ok(rec, cfg)[0]:
        return False
    if rec.get("trusted_source"):
        # a shop's tested stock: only the "not actually the item" words apply
        if title_blocked(rec["title"], excludes):
            return False
    elif assess_quality(rec, watch, cfg, excludes)[0] == "reject":
        return False
    if required and not title_has_all(rec["title"], required):
        return False
    # A 16GB watch compared against every laptop is meaningless, so the sample
    # is narrowed the same way the hunt is. Unknowns stay in - dropping them
    # thins the sample too far.
    if not spec_check(rec, watch)[0]:
        return False
    return rec["total"] > 0


def compute_market(conn, watch, cfg, excludes, *, client=None, cex=None, shops=None,
                   dead: set | None = None) -> dict | None:
    """
    The market price for a watch: the average asking price of comparable live
    listings, pooled from every source given, with the low and high of that
    sample. Returns {"avg", "lo", "hi", "n", "sources"} or None.

    client - an EbayClient, or None (no keys, or eBay not a market source)
    cex    - a CexClient, or None
    shops  - {key: (label, search_function)} from sources.py
    dead   - keys that failed for good earlier in this scan; added to here
    """
    name = watch["name"]
    cached = latest_market(conn, name, cfg["baseline_max_age_hours"],
                           cfg.get("market_sources_changed", ""))
    if cached:
        return cached

    dead = dead if dead is not None else set()
    query = watch.get("baseline_query") or watch["query"]
    lo, hi = market_range(watch)
    # The shops get a narrower window than eBay. Their searches return whole
    # product families (CeX answers "ray-ban wayfarer" with 187 pairs of
    # Ray-Ban Meta smart glasses at 95-400), and a find at the bargain cap can
    # only ever count as the same item if the average is within four times it
    # - so anything dearer than that has no business in the sample.
    shop_hi = int(watch.get("baseline_max_price") or int(watch.get("max_price", 100) or 100) * 4)
    limit = int(cfg.get("baseline_sample_size", 100) or 100)
    required = watch.get("require_terms") or []
    pairs: list[tuple[float, str]] = []

    def take(key, records):
        n = 0
        for rec in records:
            # the shops' searches are loose - see is_relevant()
            if key != "ebay" and not is_relevant(rec, watch):
                continue
            if _comparable(rec, watch, cfg, excludes, required):
                pairs.append((rec["total"], key))
                n += 1
        return n

    if client is not None and "ebay" not in dead:
        try:
            raw = ebay_search(client, query, build_filters(watch, cfg, for_baseline=True),
                              limit=limit, category_ids=watch.get("category_ids"))
            take("ebay", (normalise(item) for item in raw))
        except EbayError as exc:
            if is_auth_error(exc):
                raise                       # keys are wrong: stop, don't limp on
            log(f"  ! market price for '{name}': eBay sample failed: {exc}")

    if cex is not None and "cex" not in dead:
        try:
            seen, records = set(), []
            for q in cex_queries(query):
                # online_only off: a box CeX has priced is a price whether or
                # not one happens to be in the warehouse today.
                for hit in cex.search(q, min_price=lo, max_price=shop_hi, limit=limit,
                                      online_only=False):
                    rec = normalise_cex(hit, cfg)
                    if rec["item_id"] and rec["item_id"] not in seen:
                        seen.add(rec["item_id"])
                        records.append(rec)
                time.sleep(0.2)             # be polite
            take("cex", records)
        except CexError as exc:
            log(f"  ! market price for '{name}': CeX sample failed: {exc}")
            if exc.fatal:
                dead.add("cex")

    # The shops take a watch, so hand them one that asks the market question:
    # the typical name, the wide price window, no bargain cap.
    # hunt_query keeps the watch's own search words in play for the stores
    # that are matched by name (see is_relevant) rather than searched.
    market_watch = dict(watch, query=query, hunt_query=watch["query"], min_price=lo,
                        max_price=shop_hi, result_limit=limit)
    for key, (label, fn) in (shops or {}).items():
        if key in dead:
            continue
        try:
            take(key, fn(market_watch, cfg))
        except CexError as exc:             # sources.SourceError is a CexError
            log(f"  ! market price for '{name}': {label} sample failed: {exc}")
            if exc.fatal:
                dead.add(key)

    _, core = _market_core(pairs)
    need = int(cfg.get("market_min_sample", 5) or 5)
    if len(core) < need:
        log(f"  ! market price for '{name}': only {len(core)} clean comparables "
            f"(need {need}) - not scoring against the market this time")
        return None

    stats = market_stats([p[0] for p in pairs])
    counts: dict[str, int] = {}
    for _, key in core:
        counts[key] = counts.get(key, 0) + 1
    sources = ", ".join(f"{MARKET_LABELS.get(k, k)} {counts[k]}"
                        for k in MARKET_LABELS if counts.get(k))
    save_market(conn, name, stats, sources)
    cur = cfg["currency"]
    log(f"  market price for '{name}': average {cur} {stats['avg']:.2f} "
        f"(low {cur} {stats['lo']:.2f} - high {cur} {stats['hi']:.2f}) "
        f"from {stats['n']} listings: {sources}")
    return {"avg": stats["avg"], "lo": stats["lo"], "hi": stats["hi"],
            "n": stats["n"], "sources": sources}


def compute_baseline(client, conn, watch, cfg, excludes) -> float | None:
    """The eBay-only average, for callers that only want the one number."""
    market = compute_market(conn, watch, cfg, excludes, client=client)
    return market["avg"] if market else None


def scan_watch(client, conn, watch, cfg, baseline, pricer=None) -> tuple[int, int]:
    """eBay Buy It Now - the main source."""
    filters = build_filters(watch, cfg, for_baseline=False)
    try:
        raw = ebay_search(
            client, watch["query"],
            filters,
            limit=watch.get("result_limit", 100),
            sort=watch.get("sort", "newlyListed"),
            category_ids=watch.get("category_ids"),
        )
    except EbayError as exc:
        if is_auth_error(exc):
            raise
        log(f"  ! search failed: {exc}")
        return 0, 0

    records = [normalise(item) for item in raw]
    kept, new_hits = process_records(conn, watch, cfg, records, baseline, EBAY_BIN, pricer=pricer)
    return kept, new_hits


# What the Buy It Now source is called on a row. It was plain "eBay" until
# 2.9, which read as "all of eBay" beside "eBay auction" and "eBay refurb".
EBAY_BIN = "eBay Buy It Now"

REFURB_CONDITIONS = {
    "CERTIFIED_REFURBISHED",    # 2000 - refurbished by the manufacturer
    "EXCELLENT_REFURBISHED",    # 2010
    "VERY_GOOD_REFURBISHED",    # 2020
    "GOOD_REFURBISHED",         # 2030
}


def scan_watch_refurbished(client, conn, watch, cfg, baseline, pricer=None) -> tuple[int, int]:
    """
    eBay's own Refurbished programme - the reputable end of the site.

    These are the four graded conditions eBay only lets qualified sellers and
    brand outlets use, and they carry a warranty (typically one to two years).
    The condition guesswork is skipped: eBay has already vetted the grading,
    which is more than can be said for a seller's title.

    Refurbished stock costs more than a private used sale, so the discount bar
    drops a little - a warranty is worth real money.
    """
    allowance = int(cfg.get("refurbished_discount_allowance", 15) or 0)
    relaxed = dict(watch)
    relaxed["min_discount_pct"] = max(0, watch.get("min_discount_pct", 0) - allowance)
    relaxed["conditions"] = sorted(REFURB_CONDITIONS)

    filters = build_filters(relaxed, cfg, for_baseline=False)
    try:
        raw = ebay_search(
            client, watch["query"], filters,
            limit=watch.get("result_limit", 100),
            sort=watch.get("sort", "newlyListed"),
            category_ids=watch.get("category_ids"),
        )
    except EbayError as exc:
        if is_auth_error(exc):
            raise
        log(f"  ! refurbished search failed: {exc}")
        return 0, 0

    records = []
    for item in raw:
        rec = normalise(item)
        rec["trusted_source"] = True
        rec["quality_why"] = f"{rec['condition']} - eBay Refurbished, warranty included"
        records.append(rec)

    if not records:
        return 0, 0
    return process_records(conn, relaxed, cfg, records, baseline, "eBay refurb", pricer=pricer)


def scan_watch_auctions(client, conn, watch, cfg, baseline, pricer=None) -> tuple[int, int]:
    """
    The same hunt, but on auctions about to end.

    A cheap Buy It Now is a race against everyone else watching. An auction
    ending at 2am on a Tuesday with two bids is where things actually go under
    value. Only listings ending soon are worth showing - an auction with three
    days left is priced at nothing and tells you nothing.
    """
    name = watch["name"]
    hours = int(cfg.get("auction_ending_within_hours", 12) or 12)

    filters = ["buyingOptions:{AUCTION}"]
    cond = condition_filter(watch.get("conditions"))
    if cond:
        filters.append(cond)
    floor = watch.get("min_price", 1)
    cap = watch.get("max_price") or 100000
    filters.append(f"price:[{floor}..{cap}]")
    filters.append(f"priceCurrency:{cfg['currency']}")
    filters.append("itemLocationCountry:GB")
    filters.append("deliveryCountry:GB")

    try:
        raw = ebay_search(
            client, watch["query"], filters,
            limit=watch.get("result_limit", 100),
            sort="endingSoonest",
            category_ids=watch.get("category_ids"),
        )
    except EbayError as exc:
        if is_auth_error(exc):
            raise
        log(f"  ! auction search failed: {exc}")
        return 0, 0

    cutoff = datetime.now(timezone.utc) + timedelta(hours=hours)
    records = []
    for item in raw:
        rec = normalise(item, use_bid=True)
        ends = rec.get("ends") or ""
        if ends:
            try:
                when = datetime.fromisoformat(ends.replace("Z", "+00:00"))
            except ValueError:
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if when > cutoff:
                continue          # too far out to mean anything yet
        records.append(rec)

    if not records:
        log(f"  [eBay auction] nothing ending in the next {hours}h")
        return 0, 0
    return process_records(conn, watch, cfg, records, baseline, "eBay auction", pricer=pricer)


# --------------------------------------------------------------------------- #
# CeX
# --------------------------------------------------------------------------- #

class CexError(RuntimeError):
    """A CeX problem never stops the eBay half of a scan. `fatal` means CeX is
    switched off for the rest of this scan (refused, rate limited, no network)
    rather than failing the same way on every watch."""

    def __init__(self, message: str, code: int | None = None, fatal: bool = False):
        super().__init__(message)
        self.code = code
        self.fatal = fatal


def cex_queries(query: str) -> list[str]:
    """Turn an eBay-style query into the searches CeX's index understands.

    eBay reads "thinkpad t480 OR t490" as alternatives; Algolia would look for
    the word "or". So each alternative becomes its own search and the results
    are merged. Symbols eBay tolerates are dropped too.
    """
    return list(_cex_queries(query))


@lru_cache(maxsize=1024)
def _cex_queries(query: str) -> tuple[str, ...]:
    # is_relevant() asks for the same few watch queries once per listing.
    out = []
    for part in re.split(r"\s+OR\s+", query, flags=re.I):
        part = re.sub(r"[^\w\s.+-]", " ", part)
        part = re.sub(r"\s+", " ", part).strip()
        if part and part.lower() not in (p.lower() for p in out):
            out.append(part)
    return tuple(out[:6])


class CexClient:
    """Read-only search against the index behind uk.webuy.com."""

    def __init__(self, cfg: dict):
        self.host = (cfg.get("cex_search_host") or CEX_SEARCH_HOST).rstrip("/")
        self.app_id = cfg.get("cex_app_id") or CEX_APP_ID
        self.api_key = cfg.get("cex_api_key") or CEX_API_KEY
        self.index = cfg.get("cex_index") or CEX_INDEX

    def search(self, query: str, *, min_price=0, max_price=None, limit: int = 100,
               grades=None, online_only: bool = True) -> list[dict]:
        numeric = ["boxVisibilityOnWeb=1", "boxWebBuyAllowed=1"]
        if online_only:
            numeric.append("inStockOnline=1")   # collection-only stock can't be bought online
        if min_price:
            numeric.append(f"sellPrice>={int(min_price)}")
        if max_price:
            numeric.append(f"sellPrice<={int(max_price)}")
        params = {
            "query": query,
            "hitsPerPage": max(1, min(int(limit or 100), 1000)),
            "page": 0,
            "numericFilters": numeric,
            "attributesToRetrieve": ["objectID", "boxName", "sellPrice", "Grade",
                                     "categoryFriendlyName", "imageUrls", "stores",
                                     "inStockOnline", "ecomQuantity", "priceLastChanged",
                                     "Manufacturer", "CPU Series", "RAM", "Storage"],
            "attributesToHighlight": [],
        }
        if grades:
            params["facetFilters"] = [[f"Grade:{g}" for g in grades]]   # inner list = OR
        req = urllib.request.Request(
            f"{self.host}/1/indexes/{self.index}/query",
            data=json.dumps(params).encode("utf-8"),
            headers={
                "x-algolia-application-id": self.app_id,
                "x-algolia-api-key": self.api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Origin": "https://uk.webuy.com",
                "Referer": "https://uk.webuy.com/",
                "User-Agent": CEX_USER_AGENT,
            },
        )
        try:
            payload = _open(req, timeout=30, label="CeX")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            if exc.code in (401, 403):
                raise CexError(f"CeX search refused the request (HTTP {exc.code}). Its search "
                               f"key may have changed - see the README. CeX said: {detail}",
                               code=exc.code, fatal=True) from exc
            if exc.code == 429:
                raise CexError("CeX search rate limit hit - back off and try later.",
                               code=429, fatal=True) from exc
            raise CexError(f"CeX search failed (HTTP {exc.code}): {detail}", code=exc.code) from exc
        except EbayError as exc:      # _open's network failure, relabelled
            raise CexError(str(exc), fatal=exc.fatal) from exc
        if not isinstance(payload, dict) or "hits" not in payload:
            raise CexError(f"CeX search gave an unexpected reply: {str(payload)[:120]}")
        return payload.get("hits") or []


def _first(value) -> str:
    """CeX stores most attributes as one-element lists."""
    if isinstance(value, list):
        return str(value[0]) if value else ""
    return "" if value is None else str(value)


def normalise_cex(hit: dict, cfg: dict) -> dict:
    grade = _first(hit.get("Grade")).strip().upper()
    price = money(hit.get("sellPrice"))
    delivery = money(cfg.get("cex_delivery_charge") or 0)
    stocked = hit.get("stores") or []
    local = [s for s in (cfg.get("cex_local_stores") or []) if s in stocked]
    location = "CeX online" + (f" - also in {', '.join(local)}" if local else "")
    images = hit.get("imageUrls") or {}
    image = images.get("large") or images.get("medium") or images.get("small") or ""
    if image:
        # Category folders have spaces in them ("Laptops - Apple Mac").
        image = urllib.parse.quote(image, safe=":/?=&%")
    box = str(hit.get("objectID") or "")

    # CeX states the specs outright - no need to read them off the name.
    specs = {}
    if _first(hit.get("Manufacturer")):
        specs["brand"] = _first(hit.get("Manufacturer")).strip()
    if _first(hit.get("CPU Series")):
        specs["cpu"] = _first(hit.get("CPU Series")).strip()
    for attr, key in (("RAM", "ram_gb"), ("Storage", "storage_gb")):
        m = _SIZE_RE.search(_first(hit.get(attr)) or "")
        if m:
            specs[key] = float(m.group(1)) * (1024 if m.group(2).lower() == "tb" else 1)

    return {
        "specs": specs,
        "country": "GB",
        "bid_count": 0,
        "is_auction": False,
        "ends": "",
        "item_id": f"cex-{box}",
        "title": (hit.get("boxName") or "").strip(),
        "price": price,
        "shipping": delivery,
        "total": round(price + delivery, 2),
        "currency": "GBP",
        "free_shipping": delivery == 0.0,
        "condition": f"CeX grade {grade}" if grade else "CeX tested",
        "url": CEX_PRODUCT_URL + urllib.parse.quote(box),
        "image": image,
        "seller_name": "CeX",
        "seller_pct": 100.0,
        "seller_score": 0,
        "location": location,
        "buying_options": "FIXED_PRICE",
        "categories": hit.get("categoryFriendlyName") or "",
        "trusted_source": True,
        "quality_why": (f"grade {grade} - " if grade else "")
                       + "CeX tested stock, 24-month warranty",
    }


def scan_watch_cex(client: CexClient, conn, watch, cfg, baseline, pricer=None) -> tuple[int, int]:
    """
    The same hunt on CeX's online stock.

    Every box is tested and warrantied, so the condition guesswork is skipped
    like it is for eBay Refurbished, and the discount bar drops by the same
    allowance - shop prices sit above private sales, and the warranty is what
    you pay for. Prices are scored against the pooled market average (see
    compute_market), so "under market" means under the going asking price.
    """
    allowance = int(cfg.get("refurbished_discount_allowance", 15) or 0)
    relaxed = dict(watch)
    relaxed["min_discount_pct"] = max(0, watch.get("min_discount_pct", 0) - allowance)

    seen = set()
    records = []
    for q in cex_queries(watch["query"]):
        hits = client.search(
            q,
            min_price=watch.get("min_price", 0),
            max_price=watch.get("max_price"),
            limit=watch.get("result_limit", 100),
            grades=cfg.get("cex_grades") or None,
        )
        for hit in hits:
            rec = normalise_cex(hit, cfg)
            if not rec["item_id"] or rec["item_id"] in seen:
                continue
            seen.add(rec["item_id"])
            records.append(rec)
        time.sleep(0.2)  # be polite

    if not records:
        log("  [CeX] nothing in stock online for this watch")
        return 0, 0
    return process_records(conn, relaxed, cfg, records, baseline, "CeX", pricer=pricer)


# Fresh eBay lookups one batch (one source of one watch) may spend on
# like-for-like prices, so a single busy watch cannot use the scan's whole cap.
MODEL_LOOKUPS_PER_BATCH = 5


def process_records(conn, watch, cfg, records, baseline, source, *, pricer=None,
                    feed=False) -> tuple[int, int]:
    """
    Filter, judge and store a batch of listings from any site.

    Everything after fetching is site-agnostic: the UK check, the condition
    gates, the seller checks and the market scoring are the same whether the
    listing came from eBay's Buy It Now, Refurbished or auction listings,
    or from anywhere else added later.

    pricer - a pricing.ModelPricer, or None. With one, a listing is scored
             against live listings of its own model where that can be found,
             and against the watch's average otherwise.
    feed   - a deal feed: a post with no market price to judge it by is
             dropped rather than shown with no discount figure.
    """
    name = watch["name"]
    excludes = global_excludes(cfg) + list(watch.get("exclude_terms") or [])
    required = watch.get("require_terms") or []
    min_disc = watch.get("min_discount_pct", 0)
    min_pct = watch.get("min_seller_feedback_pct", cfg["min_seller_feedback_pct"])
    min_score = watch.get("min_seller_feedback_score", cfg["min_seller_feedback_score"])
    mode = watch.get("quality_mode", cfg.get("quality_mode", "balanced"))
    cap = watch.get("max_price")
    # `baseline` is the market price: the dict compute_market() returns, a bare
    # average (older callers), or nothing when there were too few comparables.
    watch_market = baseline if isinstance(baseline, dict) else ({"avg": baseline} if baseline else {})
    watch_avg = watch_market.get("avg") or 0.0

    from_ebay = source.startswith("eBay")
    new_hits = 0
    kept = 0
    rejected = 0
    non_uk = 0
    off_spec = 0
    off_query = 0
    not_same = 0
    held_elsewhere = 0
    unpriced = 0
    by_model = 0
    kept_ids = set()
    candidates = []
    for rec in records:
        if not rec.get("item_id"):
            continue
        if not from_ebay and not is_relevant(rec, watch):
            off_query += 1
            continue

        ok_uk, uk_why = uk_ok(rec, cfg)
        if not ok_uk:
            non_uk += 1
            continue

        trusted = bool(rec.get("trusted_source"))
        if trusted:
            # A shop that tests and warranties its stock has already answered
            # the condition question - don't second-guess it on wording alone.
            # The "not actually the item" words still apply though: a charger
            # or a case turns up for "macbook" at CeX just as it does on eBay.
            hit = title_blocked(rec["title"], excludes)
            if hit:
                verdict, why = "reject", f"title says '{hit}'"
            else:
                verdict, why = "working", rec.get("quality_why", f"{source} tested stock")
        else:
            verdict, why = assess_quality(rec, watch, cfg, excludes)
        if not quality_allows(verdict, mode):
            rejected += 1
            continue
        if required and not title_has_all(rec["title"], required):
            continue
        spec_ok, spec_why, spec_unclear = spec_check(rec, watch)
        if not spec_ok:
            off_spec += 1
            continue
        if cap and rec["total"] > cap:
            continue
        if not trusted and not rec.get("no_feedback"):
            # Feedback is an eBay idea. A shop is judged by its returns policy,
            # and a Reddit post has no feedback to judge - the row says so.
            if rec["seller_pct"] and rec["seller_pct"] < min_pct:
                continue
            if rec["seller_score"] < min_score:
                continue
        candidates.append((rec, verdict, why, spec_unclear, trusted))

    # The finds that look best against the watch's average go first: they are
    # the ones worth an eBay call to check against their own model, and the
    # ones the average is most likely to be flattering.
    candidates.sort(key=lambda c: c[0]["total"] / watch_avg if watch_avg else c[0]["total"])
    fetches_left = MODEL_LOOKUPS_PER_BATCH

    for rec, verdict, why, spec_unclear, trusted in candidates:
        market, kind = watch_market, ""
        if pricer is not None:
            before = pricer.lookups
            own = pricer.price(rec, watch, excludes, may_fetch=feed or fetches_left > 0)
            fetches_left -= pricer.lookups - before
            if own:
                market, kind = own, "model"
                by_model += 1
        avg = market.get("avg") or 0.0

        discount = None
        if avg:
            # The same rule the market sample uses: under a quarter of the
            # going rate is a different thing (a strap, a case, a cable), not
            # a 90%-off bargain. A shop with fixed, tested stock never prices
            # the real item there, and on eBay it is nearly always a part: a
            # cookbook in "air fryers", or a keyboard "for ThinkPad T14" that
            # reads as a T14 and is priced against the whole laptop. Only an
            # auction keeps its "check carefully" flag instead, because a bid
            # is not yet a final price.
            if source != "eBay auction" and rec["total"] < avg * MARKET_FAR_LOW:
                not_same += 1
                continue
            discount = round((1 - rec["total"] / avg) * 100, 1)
            if min_disc and discount < min_disc:
                continue
        elif feed:
            unpriced += 1
            continue

        flags = []
        if discount is not None and discount >= 90:
            flags.append("too-good-to-be-true")
        if not trusted and not rec.get("no_feedback") and rec["seller_score"] < 25:
            flags.append("low-feedback-seller")
        if rec["shipping"] > rec["price"]:
            flags.append("postage-heavy")
        if verdict == "unsure":
            flags.append("condition-unclear")
        if spec_unclear:
            flags.append("spec-unclear")

        rec.update(
            watch=name,
            group=watch.get("group", "Other"),
            source=source,
            baseline=avg or 0.0,
            market_min=market.get("lo") or 0.0,
            market_max=market.get("hi") or 0.0,
            market_n=market.get("n") or 0,
            market_src=market.get("sources") or "",
            market_kind=kind,
            model_label=market.get("label", "") if kind else "",
            model_ref=market.get("ref", "") if kind else "",
            discount_pct=discount if discount is not None else 0.0,
            flags="|".join(flags),
            quality=verdict,
            quality_why=why,
        )
        saved = upsert_item(conn, rec)
        if saved is None:
            held_elsewhere += 1         # another watch already has this listing
            continue
        kept += 1
        kept_ids.add(rec["item_id"])
        if saved:
            new_hits += 1
            against = f"under {market.get('label')}" if kind else "under market"
            disc_txt = f"{discount:.0f}% {against}" if discount is not None else "no market price"
            log(f"  NEW  {cfg['currency']} {rec['total']:>8.2f}  ({disc_txt}, {verdict}, {source})  {rec['title'][:58]}")

    # A listing seen again that no longer qualifies (its price went up, or it
    # turned out to be ordinary for its model) comes off the table now, rather
    # than sitting there with its old figures until it expires.
    stale = [(r["item_id"], name) for r in records
             if r.get("item_id") and r["item_id"] not in kept_ids]
    retired = 0
    for chunk in (stale[i:i + 400] for i in range(0, len(stale), 400)):
        retired += conn.executemany(
            "UPDATE items SET is_live=0 WHERE item_id=? AND watch=? AND is_live=1", chunk).rowcount
    conn.commit()
    extra = ""
    if retired > 0:
        extra += f" | {retired} no longer a deal, taken off"
    if off_query:
        extra += f" | {off_query} not what was searched for"
    if not_same:
        extra += f" | {not_same} priced too far under market to be the item"
    if unpriced:
        extra += f" | {unpriced} with no market price to judge by"
    if held_elsewhere:
        extra += f" | {held_elsewhere} already shown under another watch"
    if by_model:
        extra += f" | {by_model} priced against their own model"
    log(f"  [{source}] {kept} kept | {rejected} rejected on condition | "
        f"{off_spec} off-spec | {non_uk} non-UK{extra} | {new_hits} new")
    return kept, new_hits


# --------------------------------------------------------------------------- #
# demo data
# --------------------------------------------------------------------------- #


DEMO_ART = {
    "laptop":  "<rect x='14' y='22' width='72' height='46' rx='4' fill='#dfe6ef' stroke='#8a99ad' stroke-width='2'/><rect x='20' y='28' width='60' height='34' rx='2' fill='#2a78d6'/><rect x='6' y='68' width='88' height='7' rx='3' fill='#8a99ad'/>",
    "audio":   "<path d='M22 58V44a28 28 0 0 1 56 0v14' fill='none' stroke='#2a78d6' stroke-width='7'/><rect x='14' y='52' width='16' height='26' rx='7' fill='#184f95'/><rect x='70' y='52' width='16' height='26' rx='7' fill='#184f95'/>",
    "storage": "<rect x='16' y='30' width='68' height='40' rx='4' fill='#dfe6ef' stroke='#8a99ad' stroke-width='2'/><circle cx='50' cy='50' r='13' fill='none' stroke='#2a78d6' stroke-width='5'/><circle cx='50' cy='50' r='3' fill='#184f95'/>",
    "gpu":     "<rect x='10' y='34' width='80' height='32' rx='3' fill='#dfe6ef' stroke='#8a99ad' stroke-width='2'/><circle cx='34' cy='50' r='11' fill='#2a78d6'/><circle cx='64' cy='50' r='11' fill='#2a78d6'/><rect x='10' y='66' width='80' height='6' fill='#8a99ad'/>",
    "monitor": "<rect x='10' y='24' width='80' height='48' rx='4' fill='#2a78d6' stroke='#8a99ad' stroke-width='2'/><rect x='42' y='72' width='16' height='10' fill='#8a99ad'/><rect x='30' y='82' width='40' height='6' rx='3' fill='#8a99ad'/>",
    "tablet":  "<rect x='26' y='16' width='48' height='68' rx='6' fill='#dfe6ef' stroke='#8a99ad' stroke-width='2'/><rect x='32' y='24' width='36' height='50' rx='2' fill='#2a78d6'/>",
    "network": "<rect x='12' y='40' width='76' height='24' rx='4' fill='#dfe6ef' stroke='#8a99ad' stroke-width='2'/><circle cx='26' cy='52' r='4' fill='#0ca30c'/><circle cx='40' cy='52' r='4' fill='#0ca30c'/><circle cx='54' cy='52' r='4' fill='#2a78d6'/><circle cx='68' cy='52' r='4' fill='#2a78d6'/>",
    "tool":    "<rect x='30' y='30' width='34' height='26' rx='4' fill='#eb6834'/><rect x='40' y='56' width='16' height='26' rx='3' fill='#184f95'/><rect x='64' y='38' width='24' height='10' rx='3' fill='#8a99ad'/>",
}


def demo_image(kind: str) -> str:
    """A small inline picture so demo rows look like the real thing."""
    art = DEMO_ART.get(kind, DEMO_ART["laptop"])
    svg = ("<svg xmlns='http://www.w3.org/2000/svg' width='100' height='100' viewBox='0 0 100 100'>"
           "<rect width='100' height='100' rx='10' fill='#f1f4f8'/>" + art + "</svg>")
    return "data:image/svg+xml;utf8," + urllib.parse.quote(svg)


DEMO_ART_MAP = {'MacBook Pro 13': 'laptop', 'MacBook Air': 'laptop', 'Dell Latitude': 'laptop', 'ThinkPad T480': 'laptop', 'Sony WH-1000XM4': 'audio', 'Denon': 'audio', 'Samsung 970': 'storage', 'Synology': 'storage', 'RTX 3060': 'gpu', 'Dell U2719D': 'monitor', 'iPad Air': 'tablet', 'UniFi': 'network', 'Bosch GSB': 'tool', 'Makita DHP484': 'tool'}

DEMO_TITLES = [
    ("Laptops", "MacBook (Apple)", "MacBook Pro 13\" 2017 i5 8GB 256GB - fully working, boots to desktop", 132.0, 210.0),
    ("Laptops", "MacBook (Apple)", "Apple MacBook Air 13\" A1466 i5 8GB 128GB Ventura installed", 158.0, 265.0),
    ("Laptops", "Laptops - any brand", "Dell Latitude 7490 i5 8th gen 16GB 256GB SSD, excellent condition", 96.0, 189.0),
    ("Laptops", "ThinkPad", "Lenovo ThinkPad T480 i5 16GB 512GB - fully tested, Win 11", 141.0, 255.0),
    ("Audio", "Headphones - premium", "Sony WH-1000XM4 wireless headphones, boxed", 89.0, 175.0),
    ("Audio", "Hi-fi separates", "Denon PMA-520AE integrated amplifier, works perfectly", 84.0, 168.0),
    ("Storage", "SSDs", "Samsung 970 EVO Plus 1TB NVMe M.2 - 98% health", 34.0, 66.0),
    ("Storage", "NAS & external drives", "Synology DS218+ 2-bay NAS, no drives, fully working", 118.0, 235.0),
    ("PC components", "Graphics cards", "NVIDIA RTX 3060 Ti 8GB Founders Edition, tested working", 128.0, 218.0),
    ("Displays", "Monitors", "Dell U2719D 27\" 1440p IPS monitor with stand", 58.0, 122.0),
    ("Phones & tablets", "iPads & tablets", "iPad Air 2 64GB wifi space grey, iOS up to date", 54.0, 105.0),
    ("Networking", "Networking gear", "Ubiquiti UniFi Switch 8 POE-60W, good condition", 47.0, 98.0),
    ("Tools", "Cordless power tools", "Bosch GSB 18V-55 combi drill + 2 batteries + case", 62.0, 139.0),
    ("Tools", "Cordless power tools", "Makita DHP484 brushless combi drill body only", 66.0, 118.0),
]


def run_demo(conn, cfg) -> tuple[int, int]:
    from . import pricing
    rng = random.Random(20260814)
    now = datetime.now(timezone.utc)
    conn.execute("DELETE FROM model_prices WHERE ref LIKE ?", (pricing.DEMO_REF + "%",))
    watches = sorted({w for _, w, _, _, _ in DEMO_TITLES})
    for i, (group, watch, title, price, market) in enumerate(DEMO_TITLES):
        shipping = rng.choice([0.0, 0.0, 4.95, 8.50])
        total = round(price + shipping, 2)
        discount = round((1 - total / market) * 100, 1)
        rec = {
            "item_id": f"demo-{i}",
            "watch": watch,
            "group": group,
            "source": ("eBay refurb" if i in (6, 11)
                       else "eBay auction" if i in (2, 8) else EBAY_BIN),
            "bid_count": 3 if i in (2, 8) else 0,
            "ends": ((datetime.now(timezone.utc)
                      + timedelta(hours=5 if i == 2 else 2)).isoformat(timespec="seconds")
                     if i in (2, 8) else ""),
            "country": "GB",
            "title": title,
            "price": price,
            "shipping": shipping,
            "total": total,
            "currency": "GBP",
            "free_shipping": shipping == 0.0,
            "condition": rng.choice(["Used", "Used", "Seller refurbished"]),
            # Demo rows aren't real listings, so point at the live eBay search
            # for that item - clicking still lands somewhere useful.
            "url": ("https://www.ebay.co.uk/sch/i.html?_nkw="
                    + urllib.parse.quote_plus(title.split(" - ")[0].split(",")[0])
                    + "&LH_BIN=1&LH_PrefLoc=1&_sop=10"),
            "image": demo_image(next((v for k, v in DEMO_ART_MAP.items() if k in title), "laptop")),
            "seller_name": "outlet_store" if i in (6, 11) else f"demo_seller_{i}",
            "seller_pct": rng.choice([98.5, 99.4, 100.0, 96.2]),
            "seller_score": rng.choice([12, 148, 1902, 44]),
            "location": rng.choice(["Cardiff, GB", "Bristol, GB", "Leeds, GB", "London, GB"]),
            "baseline": market,
            "market_min": round(market * 0.72, 2),
            "market_max": round(market * 1.31, 2),
            "market_n": 40 + (i % 5) * 7,
            "market_src": "eBay %d, CeX %d, Back Market %d" % (28 + (i % 5) * 5, 8 + (i % 5), 4 + (i % 5)),
            "discount_pct": discount,
            "flags": "low-feedback-seller" if i == 0 else ("condition-unclear" if i in (1, 10) else ""),
            "quality": "unsure" if i in (1, 10) else "working",
            "quality_why": "no condition claim either way" if i in (1, 10)
                           else "title says 'fully working'",
            "specs": parse_specs(title),
        }
        # Every other row is shown priced against its own model, with a week
        # of that model's price behind it, so the demo shows both kinds.
        key = pricing.model_key(title)
        if key and i % 2 == 0:
            ref = pricing.DEMO_REF + key["core"]
            rec.update(market_kind="model", model_label=key["label"], model_ref=ref,
                       market_n=12 + i, market_src=f"eBay {12 + i}")
            for day in range(8):
                avg = round(market * (1 + rng.uniform(-0.05, 0.05)), 2) if day < 7 else market
                conn.execute(
                    "INSERT INTO model_prices (ref, label, ts, avg, lo, hi, n, sample) "
                    "VALUES (?,?,?,?,?,?,?,'[]')",
                    (ref, key["label"], (now - timedelta(days=7 - day)).isoformat(timespec="seconds"),
                     avg, round(avg * 0.72, 2), round(avg * 1.31, 2), 12 + i))
        upsert_item(conn, rec)
        if i in (3, 4, 9):
            # a seller who has dropped the price since the listing was first seen
            was = round(total * 1.12, 2)
            conn.execute("DELETE FROM price_points WHERE item_id=?", (rec["item_id"],))
            for days_ago, value in ((6, was), (0, total)):
                conn.execute("INSERT INTO price_points (item_id, ts, total) VALUES (?,?,?)",
                             (rec["item_id"],
                              (now - timedelta(days=days_ago)).isoformat(timespec="seconds"), value))
    # One market row per day for the last eight days, tagged as demo so a real
    # scan never scores listings against these made-up numbers.
    for watch in watches:
        base = rng.uniform(120, 320)
        for day in range(8):
            avg = round(base * (1 + rng.uniform(-0.06, 0.06)), 2)
            ts = (now - timedelta(days=7 - day)).isoformat(timespec="seconds")
            save_market(conn, watch, {"avg": avg, "median": round(avg * 0.97, 2),
                                      "lo": round(avg * 0.72, 2), "hi": round(avg * 1.31, 2),
                                      "p10": round(avg * 0.78, 2), "p90": round(avg * 1.24, 2),
                                      "n": 40}, DEMO_MARKET_TAG + " (eBay 28, CeX 8, Back Market 4)", ts)
    conn.commit()
    return len(DEMO_TITLES), len(DEMO_TITLES)


# --------------------------------------------------------------------------- #
# dashboard
# --------------------------------------------------------------------------- #

def feed_min_discount(cfg: dict) -> float:
    try:
        return max(0.0, min(95.0, float(cfg.get("feed_min_discount_pct", 10))))
    except (TypeError, ValueError):
        return 10.0


def drop_mismatched(conn, cfg) -> int:
    """
    Retire saved listings that the current rules would not keep:
    ones that don't name what their watch searches for, and ones priced under
    a quarter of their market average. Clears out what earlier versions let
    through without waiting a week for it to expire.
    """
    from .sources import FEED_SOURCE_LABELS
    feed_min = feed_min_discount(cfg)
    watches = {w.get("name"): w for w in cfg.get("watches", []) if isinstance(w, dict)}
    gone = []
    for row in conn.execute(
        "SELECT item_id, watch, source, title, specs, total, baseline, discount_pct "
        "FROM items WHERE is_live=1"
    ).fetchall():
        if str(row["item_id"]).startswith("demo-"):
            continue
        if (row["source"] or "eBay").startswith("eBay"):
            # eBay rows are only re-judged when a search returns them again,
            # so one saved before a rule existed would sit there for a week.
            watch = watches.get(row["watch"]) or {}
            excludes = global_excludes(cfg) + list(watch.get("exclude_terms") or [])
            if title_blocked(row["title"] or "", excludes) or (
                    row["source"] != "eBay auction" and row["baseline"]
                    and row["total"] < row["baseline"] * MARKET_FAR_LOW):
                gone.append((row["item_id"],))
            continue
        if row["source"] in FEED_SOURCE_LABELS and (
                not row["baseline"] or (row["discount_pct"] or 0) < feed_min):
            gone.append((row["item_id"],))      # 2.9: feeds show deals, not every match
            continue
        watch = watches.get(row["watch"])
        if watch is None:
            continue
        rec = {"title": row["title"] or "", "specs": row["specs"] or ""}
        if not is_relevant(rec, watch) or (
                row["baseline"] and row["total"] < row["baseline"] * MARKET_FAR_LOW):
            gone.append((row["item_id"],))
    if gone:
        conn.executemany("UPDATE items SET is_live=0 WHERE item_id=?", gone)
        conn.commit()
        log(f"Retired {len(gone)} saved listing(s) the current rules would not keep.")
    return len(gone)


def expire_stale(conn, cfg) -> int:
    """
    Retire listings we haven't seen for a while.

    Items get sold. Without this the dashboard slowly fills with things that
    went days ago, and because it sorts by discount the best of them sit
    permanently at the top.
    """
    days = int(cfg.get("listing_expiry_days", 7) or 7)
    now = datetime.now(timezone.utc)
    cur = conn.execute(
        "UPDATE items SET is_live=0 WHERE is_live=1 AND last_seen < ?",
        ((now - timedelta(days=days)).isoformat(timespec="seconds"),),
    )
    retired = cur.rowcount
    if retired:
        log(f"Retired {retired} listing(s) not seen in {days} days.")

    # An auction that has ended is gone whenever it was last seen. `ends` is
    # eBay's itemEndDate ("...T12:00:00.000Z") or an ISO time with an offset,
    # so it is parsed rather than compared as text.
    ended = []
    for row in conn.execute(
        "SELECT item_id, ends FROM items WHERE is_live=1 AND COALESCE(ends, '') != ''"
    ).fetchall():
        try:
            when = datetime.fromisoformat(str(row["ends"]).strip().replace("Z", "+00:00"))
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when < now:
            ended.append((row["item_id"],))
    if ended:
        conn.executemany("UPDATE items SET is_live=0 WHERE item_id=?", ended)
        log(f"Retired {len(ended)} auction(s) that have ended.")
    conn.commit()
    return retired + len(ended)


def collect_dashboard_data(conn, cfg) -> dict:
    items = [dict(r) for r in conn.execute(
        "SELECT * FROM items WHERE is_live=1 ORDER BY discount_pct DESC, total ASC"
    ).fetchall()]

    history: dict[str, list] = {}
    for row in conn.execute(
        "SELECT watch, ts, median, mean, lo, hi, sample_n, sources FROM baselines ORDER BY id ASC"
    ).fetchall():
        avg = row["mean"] or row["median"]      # rows from before 2.6 only have a median
        history.setdefault(row["watch"], []).append(
            {"ts": row["ts"], "avg": avg, "median": avg, "lo": row["lo"] or 0,
             "hi": row["hi"] or 0, "n": row["sample_n"] or 0, "sources": row["sources"] or ""}
        )

    runs = [dict(r) for r in conn.execute(
        "SELECT * FROM runs ORDER BY id DESC LIMIT 20"
    ).fetchall()]

    groups: dict[str, list] = {}
    for i in items:
        groups.setdefault(i.get("grp") or "Other", set()).add(i["watch"])

    from . import pricing
    from .sources import FEED_SOURCE_LABELS
    model_history = pricing.dashboard_extras(conn, items, FEED_SOURCE_LABELS)

    return {
        "generated": now_utc(),
        "currency": cfg["currency"],
        "items": items,
        "history": history,
        "model_history": model_history,
        "runs": runs,
        "watches": sorted({i["watch"] for i in items}),
        "groups": {g: sorted(w) for g, w in sorted(groups.items())},
        "enabled_watches": sum(1 for w in cfg.get("watches", []) if w.get("enabled", True)),
        "total_watches": len(cfg.get("watches", [])),
    }


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def select_watches(cfg, names=None, group=None):
    """Work out which watches a run should scan. Returns None on a bad request."""
    watches = cfg.get("watches") or []
    if not watches:
        log("No watches configured.")
        return None

    if names:
        if isinstance(names, str):
            names = names.split(",")
        wanted = [n.strip().lower() for n in names if n.strip()]
        chosen = [w for w in watches if w["name"].lower() in wanted]
        missing = [n for n in wanted if not any(w["name"].lower() == n for w in watches)]
        if missing:
            log(f"No watch called: {', '.join(missing)}")
            return None
        return chosen  # an explicitly named watch runs even if switched off

    if group:
        if isinstance(group, str):
            group = group.split(",")
        wanted = [g.strip().lower() for g in group if g.strip()]
        chosen = [w for w in watches
                  if w.get("group", "Other").lower() in wanted and w.get("enabled", True)]
        if not chosen:
            log(f"No enabled watches in group(s): {', '.join(wanted)}")
            return None
        return chosen

    chosen = [w for w in watches if w.get("enabled", True)]
    if not chosen:
        log("Every watch is switched off - turn at least one on.")
        return None
    return chosen


# --------------------------------------------------------------------------- #
# a whole scan
# --------------------------------------------------------------------------- #

def credentials() -> tuple[str, str]:
    """API keys, from the stored credentials file or the environment."""
    from .paths import CREDS_PATH
    client_id = os.environ.get("EBAY_CLIENT_ID", "").strip()
    client_secret = os.environ.get("EBAY_CLIENT_SECRET", "").strip()
    if client_id and client_secret:
        return client_id, client_secret
    if CREDS_PATH.exists():
        try:
            data = json.loads(CREDS_PATH.read_text(encoding="utf-8"))
            return data.get("client_id", "").strip(), data.get("client_secret", "").strip()
        except (json.JSONDecodeError, OSError):
            pass
    return "", ""


def save_credentials(client_id: str, client_secret: str) -> None:
    from .paths import CREDS_PATH
    tmp = CREDS_PATH.with_name(CREDS_PATH.name + ".tmp")
    tmp.write_text(
        json.dumps({"client_id": client_id.strip(),
                    "client_secret": client_secret.strip()}, indent=2),
        encoding="utf-8",
    )
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, CREDS_PATH)
    if TOKEN_CACHE.exists():
        try:
            TOKEN_CACHE.unlink()  # keys changed, so the cached token is stale
        except OSError:
            pass


def scan_all(cfg, conn, *, names=None, group=None, demo=False, progress=None,
             auto=False):
    """
    Run a full scan. `progress` is called with (done, total, watch_name).
    Returns a summary dict.
    """
    watches = [] if demo else select_watches(cfg, names=names, group=group)
    if watches is None:
        return {"ok": False, "error": "No watches selected.", "scanned": 0, "new_hits": 0}

    scanned = new_hits = 0

    if demo:
        log("Demo data - no eBay calls made.")
        scanned, new_hits = run_demo(conn, cfg)
    else:
        sites_cfg = cfg.get("sites") or {"ebay": True}
        use_ebay = bool(sites_cfg.get("ebay", True))
        use_refurb = bool(sites_cfg.get("ebay_refurbished", True))
        use_auctions = bool(sites_cfg.get("ebay_auctions", True))
        use_cex = bool(sites_cfg.get("cex", False))

        from . import sources as extra
        extra_on = {k: bool(sites_cfg.get(k, False)) for k in extra.SOURCES}

        if not (use_ebay or use_refurb or use_auctions or use_cex or any(extra_on.values())):
            return {"ok": False, "scanned": 0, "new_hits": 0,
                    "error": "Every source is switched off - turn one on in Settings."}

        # eBay needs keys; CeX does not. Without keys the eBay sources are
        # skipped for this scan rather than the whole scan refusing to run.
        client = None
        if use_ebay or use_refurb or use_auctions:
            client_id, client_secret = credentials()
            if client_id and client_secret:
                client = EbayClient(client_id, client_secret, cfg["marketplace"])
                if auto:
                    client.call_cap = call_budget(cfg)
            elif use_cex or any(extra_on.values()):
                log("No eBay API keys saved - searching the shops and feeds only this time. "
                    "The market price comes from the shops alone until the keys are added.")
                use_ebay = use_refurb = use_auctions = False
            else:
                return {"ok": False, "scanned": 0, "new_hits": 0,
                        "error": "No eBay API keys saved yet - add them in Settings."}
        cex = CexClient(cfg) if use_cex else None

        # The market price is pooled from its own list of sources, whether or
        # not each one is also switched on for hunting.
        market_on = {**DEFAULT_CONFIG["market_sources"], **(cfg.get("market_sources") or {})}
        market_client = client if market_on.get("ebay") else None
        market_cex = (cex or CexClient(cfg)) if market_on.get("cex") else None
        market_shops = {k: (extra.SOURCES[k][0], extra.SOURCES[k][2])
                        for k in MARKET_LABELS
                        if k not in ("ebay", "cex") and market_on.get(k) and k in extra.SOURCES}
        market_dead: set[str] = set()
        # Like-for-like prices come from eBay, so they need the keys, whether
        # or not eBay is switched on as somewhere to hunt.
        from . import pricing
        price_client = client
        if price_client is None and cfg.get("model_pricing", True):
            client_id, client_secret = credentials()
            if client_id and client_secret:
                price_client = EbayClient(client_id, client_secret, cfg["marketplace"])
                if auto:
                    price_client.call_cap = call_budget(cfg)
        pricer = pricing.ModelPricer(conn, cfg, price_client)
        shops = {k: extra.SOURCES[k] for k, on in extra_on.items() if on and extra.SOURCES[k][1] == "shop"}
        feeds = {k: extra.SOURCES[k] for k, on in extra_on.items() if on and extra.SOURCES[k][1] == "feed"}

        active = [n for n, on in (("Buy It Now", use_ebay),
                                  ("Refurbished", use_refurb),
                                  ("auctions", use_auctions),
                                  ("CeX", use_cex)) if on]
        active += [v[0] for v in shops.values()] + [v[0] for v in feeds.values()]

        # Feeds are fetched once per scan and matched against every watch.
        feed_hits: dict[str, dict[str, list]] = {}
        for key, (label, _, fn) in feeds.items():
            try:
                records = fn(cfg)
                feed_hits[label] = extra.match_feed_to_watches(records, watches)
                log(f"[{label}] {len(records)} in the feed, "
                    f"{sum(len(v) for v in feed_hits[label].values())} match a watch")
            except extra.SourceError as exc:
                log(f"  ! {label}: {exc}")
        total = len(watches)
        drop_mismatched(conn, cfg)
        log(f"Scanning {total} watch(es), UK only, via {' + '.join(active)}.")

        for i, watch in enumerate(watches, 1):
            if progress:
                progress(i - 1, total, watch["name"])
            log(f"- {watch['name']}: '{watch['query']}' up to "
                f"{cfg['currency']} {watch.get('max_price', '-')}")

            baseline = None
            try:
                # One market price per watch, worked out once and shared by
                # every source: the average of comparable listings across
                # eBay (when there are keys) and the shops, kept for
                # baseline_max_age_hours. So a CeX or Back Market find is
                # scored against the market whether or not eBay is in play.
                baseline = latest_market(conn, watch["name"],
                                         cfg["baseline_max_age_hours"],
                                         cfg.get("market_sources_changed", ""))
                if baseline is None:
                    excludes = (global_excludes(cfg)
                                + list(watch.get("exclude_terms") or []))
                    baseline = compute_market(conn, watch, cfg, excludes,
                                              client=market_client, cex=market_cex,
                                              shops=market_shops, dead=market_dead)
                    # A source that refused the price sample outright will
                    # refuse the hunt too - drop it now rather than erroring
                    # once more per watch.
                    for key in market_dead:
                        if key in shops:
                            log(f"  {shops[key][0]} switched off for the rest of this scan.")
                            del shops[key]
                    if "cex" in market_dead and cex is not None:
                        log("  CeX switched off for the rest of this scan.")
                        cex = None

                if use_ebay:
                    kept, new = scan_watch(client, conn, watch, cfg, baseline, pricer)
                    scanned += kept
                    new_hits += new

                if use_refurb:
                    kept, new = scan_watch_refurbished(client, conn, watch, cfg, baseline, pricer)
                    scanned += kept
                    new_hits += new

                if use_auctions:
                    kept, new = scan_watch_auctions(client, conn, watch, cfg, baseline, pricer)
                    scanned += kept
                    new_hits += new
            except EbayError as exc:
                log(f"  ! {exc}")
                if is_auth_error(exc):
                    return {"ok": False, "scanned": scanned, "new_hits": new_hits,
                            "error": str(exc)}

            if cex is not None:
                try:
                    kept, new = scan_watch_cex(cex, conn, watch, cfg, baseline, pricer)
                    scanned += kept
                    new_hits += new
                except CexError as exc:
                    log(f"  ! {exc}")
                    if exc.fatal:
                        log("  CeX switched off for the rest of this scan.")
                        cex = None

            for key in list(shops):
                label, _, fn = shops[key]
                try:
                    records = fn(watch, cfg)
                    if records:
                        relaxed = dict(watch)
                        relaxed["min_discount_pct"] = max(
                            0, watch.get("min_discount_pct", 0)
                            - int(cfg.get("refurbished_discount_allowance", 15) or 0))
                        kept, new = process_records(conn, relaxed, cfg, records, baseline, label,
                                                    pricer=pricer)
                        scanned += kept
                        new_hits += new
                except extra.SourceError as exc:
                    log(f"  ! {label}: {exc}")
                    if exc.fatal:
                        log(f"  {label} switched off for the rest of this scan.")
                        del shops[key]

            for label, per_watch in feed_hits.items():
                hits = per_watch.get(watch["name"])
                if hits:
                    # A feed has its own, lower bar: a post is shown when it
                    # is under its market price by feed_min_discount_pct, and
                    # not at all when there is no market price to judge it by
                    # (until 2.9 every match was shown, over market or not). A
                    # Reddit title rarely says "fully working", so strict
                    # watches relax to balanced here - broken is still rejected.
                    feed_watch = dict(watch, min_discount_pct=feed_min_discount(cfg))
                    if feed_watch.get("quality_mode", cfg.get("quality_mode")) == "strict":
                        feed_watch["quality_mode"] = "balanced"
                    kept, new = process_records(conn, feed_watch, cfg, hits, baseline, label,
                                                pricer=pricer, feed=True)
                    scanned += kept
                    new_hits += new

        if progress:
            progress(total, total, "")
        if pricer.lookups:
            log(f"Like-for-like prices: {pricer.lookups} model(s) looked up on eBay this scan"
                + (" - the cap for one scan; the rest are checked on later scans."
                   if pricer.left <= 0 else "."))
        if price_client is not None and price_client is not client:
            pass                                      # its calls are in CALLS already
        pricing.prune(conn)

    if not demo and client is not None and names is None and group is None:
        # What a full scan really costs, for pacing the automatic ones. Eased
        # down slowly: a scan that found its market prices cached is cheaper
        # than the next one that has to fetch them again.
        CALLS.set_scan_cost(max(client.calls_made, int(CALLS.scan_cost * 0.9)))
        log(f"eBay calls: {client.calls_made:,} this scan, {CALLS.used():,} of "
            f"{EBAY_DAILY_LIMIT:,} in the last 24 hours.")

    if not demo:
        expire_stale(conn, cfg)

    conn.execute(
        "INSERT INTO runs (ts, watches, scanned, new_hits, note) VALUES (?,?,?,?,?)",
        (now_utc(), len(watches), scanned, new_hits, "demo" if demo else ""),
    )
    conn.commit()
    return {"ok": True, "scanned": scanned, "new_hits": new_hits,
            "watches": len(watches), "error": ""}


# --------------------------------------------------------------------------- #
# the watch catalogue
# --------------------------------------------------------------------------- #

# Junk that turns up across whole families of searches. Kept here so each watch
# stays readable and you only fix a mistake once.
JUNK = {
    "computing": ["screen", "lcd", "display panel", "digitiser", "digitizer",
                  "hinge", "hinges", "bezel", "webcam", "wifi card", "ribbon",
                  "flex cable", "fan", "heatsink", "thermal", "sticker", "badge",
                  "sleeve", "bag", "backpack", "stand", "riser", "cooling pad",
                  "docking station", "dock", "port replicator", "psu", "power supply",
                  "adapter", "adaptor", "charger", "screws", "screw set", "feet",
                  "manual", "driver disc", "recovery disc", "licence",
                  "license key", "windows key", "office key"],
    "audio": ["earpads", "ear pads", "pads only", "cushions", "headband",
              "replacement pads", "cable only", "aux cable", "case only",
              "carry case", "hard case", "stand", "hanger", "fake", "copy",
              "clone", "airpods case"],
    "storage": ["caddy", "enclosure only", "bracket", "sata cable", "screws",
                "adapter only", "sled", "rails", "tray only", "faulty sectors",
                "bad sectors", "clicking", "not detected"],
}


def _junk(kind, *keep):
    """A JUNK family minus the words that describe the item itself for this
    watch - "lcd", "screen" and "stand" are junk for a laptop search but are
    how an ordinary monitor or TV is described, as "fan" is for a GPU."""
    return [t for t in JUNK[kind] if t not in keep]


def _w(name, group, query, baseline_query, max_price, min_discount=40, *,
       enabled=True, min_price=10, quality="balanced", conditions=None,
       require=None, exclude=None, note="", brands=None, cpus=None,
       min_ram=0, min_storage=0, specs_required=False):
    """Build one watch entry. Keeps the catalogue below readable."""
    return {
        "name": name,
        "group": group,
        "enabled": enabled,
        "query": query,
        "baseline_query": baseline_query,
        "max_price": max_price,
        "min_price": min_price,
        "min_discount_pct": min_discount,
        "quality_mode": quality,
        "conditions": conditions or ["USED", "SELLER_REFURBISHED", "CERTIFIED_REFURBISHED"],
        "require_terms": require or [],
        "exclude_terms": exclude or [],
        "sort": "newlyListed",
        "result_limit": 100,
        "note": note,
        # Spec filters - see spec_check(). Empty means "don't care".
        "brands": brands or [],
        "cpus": cpus or [],
        "min_ram_gb": min_ram,
        "min_storage_gb": min_storage,
        "specs_required": specs_required,
    }


WATCH_CATALOGUE = [
    # ---- Laptops ---------------------------------------------------------- #
    _w("Laptops - any brand", "Laptops",
       "laptop i5 OR laptop i7 OR laptop ryzen OR ultrabook laptop", "laptop i5 8gb ssd", 130, 45,
       min_price=30,
       require=["laptop"],
       exclude=JUNK["computing"] + ["celeron", "pentium", "atom", "chromebook",
                                    "emmc", "windows 7", "vista", "netbook"],
       note="Broad sweep. Cheap laptops are usually cheap for a reason - read the listing."),
    _w("MacBook (Apple)", "Laptops",
       "macbook", "macbook pro 13 i5", 200, 40,
       min_price=30,
       require=["macbook"],
       exclude=JUNK["computing"] + ["a1181", "2008", "2009", "2010", "2011",
                                    "core 2 duo", "skin", "cover", "hub"],
       note="Pre-2012 models are e-waste - excluded by year."),
    _w("ThinkPad", "Laptops",
       "thinkpad t480 OR thinkpad t490 OR thinkpad x1 carbon OR thinkpad t14", "thinkpad t480 i5 16gb", 150, 40,
       min_price=30,
       require=["thinkpad"],
       exclude=JUNK["computing"] + ["t400", "t410", "t420", "t430", "x220", "x230"],
       note="Best value-to-reliability ratio in used laptops."),
    _w("Dell business laptops", "Laptops",
       "dell latitude OR dell precision OR dell xps", "dell latitude 7490 i5", 140, 40,
       min_price=30,
       require=["dell"],
       exclude=JUNK["computing"] + ["celeron", "e6410", "e6420", "e6430"],
       note=""),
    _w("Gaming laptops", "Laptops",
       "gaming laptop gtx OR gaming laptop rtx", "gaming laptop rtx 3060", 320, 40,
       enabled=False, min_price=80,
       require=["laptop"],
       exclude=JUNK["computing"] + ["gtx 950", "gtx 960", "gtx 1050"],
       note="Off by default - these rarely go cheap and often run hot."),

    # ---- Audio ------------------------------------------------------------ #
    _w("Headphones - premium", "Audio",
       "sony wh-1000xm4 OR sony wh-1000xm5 OR bose quietcomfort OR sennheiser momentum",
       "sony wh-1000xm4", 95, 45,
       exclude=JUNK["audio"], note=""),
    _w("Earbuds", "Audio",
       "airpods pro OR sony wf-1000xm4 OR galaxy buds pro", "airpods pro 2nd gen", 70, 45,
       exclude=JUNK["audio"] + ["left only", "right only", "single earbud",
                                "one earbud", "charging case only"],
       note="Single-bud listings are the main trap here - excluded."),
    _w("Hi-fi separates", "Audio",
       "integrated amplifier OR av receiver OR hifi cd player",
       "denon OR marantz integrated amplifier", 120, 45,
       enabled=False, min_price=25,
       exclude=JUNK["audio"] + ["remote only", "speaker only", "no remote"],
       note="Off by default - heavy, usually collection only."),
    _w("Speakers - portable & smart", "Audio",
       "sonos speaker OR jbl charge OR ue boom OR bose soundlink", "sonos one", 85, 45,
       exclude=JUNK["audio"] + ["grille only", "mount", "bracket"], note=""),

    # ---- Storage ---------------------------------------------------------- #
    _w("SSDs", "Storage",
       "samsung 970 evo OR samsung 980 ssd OR samsung 990 ssd OR crucial mx500 OR wd black sn770",
       "samsung 980 1tb nvme", 55, 40,
       min_price=10, conditions=["USED", "NEW", "SELLER_REFURBISHED"],
       require=["ssd"],
       exclude=JUNK["storage"] + ["128gb", "120gb", "240gb", "256gb"],
       note="Sub-500GB excluded - not worth the postage."),
    _w("Hard drives - desktop & NAS", "Storage",
       "wd red hard drive OR seagate ironwolf OR toshiba n300",
       "wd red 4tb nas hard drive", 70, 40,
       min_price=10, require=["tb"],
       exclude=JUNK["storage"] + ["500gb", "1tb", "green"],
       note="4TB+ only. Always check SMART power-on hours when it arrives."),
    _w("NAS & external drives", "Storage",
       "synology nas OR qnap nas OR external hard drive 4tb", "synology ds220+", 140, 40,
       min_price=20,
       exclude=JUNK["storage"] + ["ds115", "ds116", "no psu"],
       note=""),
    _w("Memory & RAM", "Storage",
       "ddr4 16gb OR ddr4 32gb", "ddr4 16gb 3200 desktop ram", 40, 40,
       enabled=False, min_price=8, conditions=["USED", "NEW"],
       require=["ddr4"], exclude=["ddr3", "ddr2", "server", "ecc reg", "rdimm"],
       note="Off by default - cheap enough new that real bargains are rare."),

    # ---- PC components ---------------------------------------------------- #
    _w("Graphics cards", "PC components",
       "rtx 3060 OR rtx 3070 OR rtx 4060 OR rx 6700",
       "rtx 3060 12gb graphics card", 170, 40,
       min_price=40,
       exclude=_junk("computing", "fan") + ["gtx 1050", "gtx 1060", "gt 710", "gt 1030",
                                    "mining", "mined", "no fans"],
       note="Ex-mining cards are the classic trap - set Condition to Strict if that worries you."),
    _w("Mini PCs & SFF desktops", "PC components",
       "optiplex micro OR thinkcentre tiny OR intel nuc OR prodesk mini",
       "optiplex 5060 micro i5", 110, 40,
       min_price=25,
       exclude=JUNK["computing"] + ["barebones", "celeron"],
       note="Excellent little home-server and media-box candidates."),

    # ---- Displays & peripherals ------------------------------------------- #
    _w("Monitors", "Displays",
       "27 inch 1440p monitor OR ultrawide monitor OR 4k monitor",
       "dell 27 inch 1440p monitor", 90, 45,
       min_price=25,
       exclude=_junk("computing", "screen", "lcd", "stand") + ["dead pixel", "dead pixels", "backlight bleed",
                                    "burn in", "burn-in", "no stand"],
       note="Postage is the killer here - watch for collection-only."),
    _w("Keyboards & mice", "Displays",
       "mechanical keyboard OR logitech mx master OR keychron",
       "keychron k2 mechanical keyboard", 45, 45,
       enabled=False, min_price=12,
       exclude=["keycaps", "keycap set", "switches only", "membrane", "rubber dome"],
       note="Off by default."),

    # ---- Phones & tablets ------------------------------------------------- #
    _w("iPads & tablets", "Phones & tablets",
       "ipad OR galaxy tab", "ipad air 64gb wifi", 120, 40,
       min_price=25,
       exclude=JUNK["computing"] + ["case", "folio", "screen protector",
                                    "stylus", "pencil", "ipad 2", "ipad 3", "ipad 4"],
       note="iCloud-locked units are caught by the global blocklist."),
    _w("Phones", "Phones & tablets",
       "iphone 12 OR iphone 13 OR pixel 7 OR galaxy s22", "iphone 12 128gb unlocked",
       180, 40, enabled=False, min_price=40,
       exclude=JUNK["computing"] + ["case", "cover", "screen protector", "cracked back",
                                    "network locked", "on ee", "on o2", "on vodafone"],
       note="Off by default - highest scam rate of any category. Turn on if you want it."),

    # ---- Networking & smart home ------------------------------------------ #
    _w("Networking gear", "Networking",
       "ubiquiti unifi OR mikrotik OR managed switch poe", "unifi switch 8 poe", 80, 45,
       min_price=15,
       exclude=JUNK["computing"] + ["cloud key gen1", "no poe injector"],
       note=""),
    _w("Smart home", "Networking",
       "philips hue OR tado OR nest thermostat OR shelly", "philips hue starter kit", 55, 45,
       min_price=12,
       exclude=["bulb only", "single bulb", "no bridge"],
       note=""),

    # ---- Tools ------------------------------------------------------------ #
    _w("Cordless power tools", "Tools",
       "makita cordless drill OR dewalt cordless drill OR bosch professional cordless drill OR makita multi tool OR dewalt multi tool",
       "makita 18v combi drill", 70, 45,
       min_price=15, conditions=["USED", "NEW", "SELLER_REFURBISHED"],
       exclude=["battery only", "charger only", "case only", "toy", "kids",
                "empty case", "bag only", "clone", "replica"],
       note="Body-only listings are genuine bargains if you already have batteries."),
    _w("Hand & garden tools", "Tools",
       "makita hedge trimmer OR bosch hedge trimmer OR mitre saw OR electric planer", "bosch mitre saw", 80, 45,
       enabled=False, min_price=15,
       exclude=["blade only", "blades only", "handle only"],
       note="Off by default."),

    # ---- Cameras & other tech --------------------------------------------- #
    _w("Cameras & lenses", "Cameras",
       "canon eos OR nikon dslr OR sony alpha", "canon eos 750d body", 130, 45,
       enabled=False, min_price=30,
       exclude=["lens cap", "strap", "bag only", "battery only", "body cap",
                "fungus", "haze", "scratched glass", "shutter fault"],
       note="Off by default - shutter count matters more than price."),
    _w("Retro & handheld gaming", "Cameras",
       "steam deck OR nintendo switch OR retro console", "nintendo switch console", 140, 40,
       enabled=False, min_price=25,
       exclude=["joy con only", "joy-con only", "dock only", "game only",
                "drift", "joycon drift", "no charger"],
       note="Off by default. Joy-Con drift is the thing to watch for."),

    # ---- added in 2.1 ----------------------------------------------------- #
    _w("Surface & 2-in-1s", "Laptops",
       "microsoft surface pro OR surface laptop OR lenovo yoga",
       "microsoft surface pro 7 i5", 160, 40,
       enabled=False, min_price=40,
       exclude=JUNK["computing"] + ["type cover only", "pen only", "surface rt",
                                    "surface 2", "surface 3"],
       note="Off by default - Surface RT models are useless, excluded by name."),
    _w("Soundbars", "Audio",
       "sonos beam OR samsung soundbar OR yamaha soundbar", "sonos beam gen 2", 110, 45,
       min_price=25,
       exclude=JUNK["audio"] + ["remote only", "sub only", "subwoofer only",
                                "wall bracket", "no remote"],
       note="Big drops when people upgrade TVs. Check the sub is included."),
    _w("Turntables & hi-fi kit", "Audio",
       "technics turntable OR rega planar OR audio technica lp", "audio technica lp120",
       130, 45, enabled=False, min_price=30,
       exclude=JUNK["audio"] + ["stylus only", "needle only", "cartridge only",
                                "belt only", "lid only", "dust cover"],
       note="Off by default - heavy and easily damaged in post."),
    _w("DACs & headphone amps", "Audio",
       "fiio OR schiit OR topping dac OR headphone amplifier", "fiio dac amp", 75, 45,
       enabled=False, min_price=15, exclude=JUNK["audio"],
       note="Off by default - a niche, but bargains are common."),
    _w("CPUs", "PC components",
       "intel i5 cpu OR intel i7 cpu OR ryzen 5 processor OR ryzen 7 processor", "ryzen 5 5600 cpu", 85, 40,
       min_price=15, conditions=["USED", "NEW"],
       exclude=JUNK["computing"] + ["cooler only", "fan only", "bent pins",
                                    "no pins", "delidded", "engineering sample"],
       note="Bent pins are the classic write-off - excluded by name."),
    _w("Desktop PCs", "PC components",
       "gaming pc OR desktop pc i5 OR desktop pc i7", "gaming pc i5 gtx", 220, 40,
       enabled=False, min_price=50,
       exclude=JUNK["computing"] + ["case only", "no gpu", "no ram", "no hdd",
                                    "office pc", "celeron", "pentium"],
       note="Off by default - postage on a tower usually kills the deal."),
    _w("TVs", "Displays",
       "43 inch smart tv OR 50 inch smart tv OR 55 inch smart tv OR oled tv OR qled tv", "50 inch 4k smart tv",
       200, 50, enabled=False, min_price=50,
       exclude=_junk("computing", "screen", "lcd", "stand") + ["stand only", "remote only", "cracked screen",
                                    "lines on screen", "no picture", "for parts"],
       note="Off by default - almost always collection only, and screens crack in transit."),
    _w("Projectors", "Displays",
       "epson projector OR benq projector OR portable projector", "epson full hd projector",
       120, 45, enabled=False, min_price=25,
       exclude=JUNK["computing"] + ["lamp only", "bulb only", "no lamp", "low lamp",
                                    "lamp hours", "800x600", "svga"],
       note="Off by default. Lamp hours matter more than price - always ask."),
    _w("Smartwatches & fitness", "Phones & tablets",
       "apple watch OR garmin OR fitbit sense", "apple watch series 6", 110, 40,
       min_price=20,
       exclude=JUNK["computing"] + ["strap only", "band only", "charger only",
                                    "screen protector", "case only", "icloud"],
       note="Strap-only listings are the main noise here."),
    _w("E-readers", "Phones & tablets",
       "kindle paperwhite OR kobo clara OR onyx boox", "kindle paperwhite", 55, 40,
       min_price=12,
       exclude=JUNK["computing"] + ["cover only", "case only", "screen protector",
                                    "ads", "special offers", "registered"],
       note="Watch for accounts still registered to the seller."),
    _w("Raspberry Pi & SBCs", "PC components",
       "raspberry pi 4 OR raspberry pi 5 OR orange pi OR odroid", "raspberry pi 4 4gb", 55, 40,
       min_price=10, conditions=["USED", "NEW"],
       exclude=JUNK["computing"] + ["case only", "heatsink only", "zero w",
                                    "pi 2", "pi 3", "hat only"],
       note="Great for a home server. Pi 4 4GB+ is the sweet spot."),
    _w("Servers & homelab", "PC components",
       "dell poweredge OR hp proliant OR mini server", "dell poweredge t30", 160, 45,
       enabled=False, min_price=40,
       exclude=JUNK["computing"] + ["rails only", "caddy only", "no drives",
                                    "chassis only", "no ram"],
       note="Off by default - loud, power-hungry, but very cheap for the specs."),
    _w("Dashcams & action cams", "Cameras",
       "gopro hero OR nextbase dashcam OR insta360", "gopro hero 9", 95, 45,
       min_price=20,
       exclude=["mount only", "case only", "battery only", "housing only",
                "no battery", "screen only", "fake", "copy"],
       note="Handy for the Polo. Check the battery holds charge."),
    _w("Drones", "Cameras",
       "dji mini OR dji mavic OR drone with camera", "dji mini 2", 180, 45,
       enabled=False, min_price=40,
       exclude=["propellers only", "props only", "battery only", "controller only",
                "case only", "toy", "crashed", "no controller"],
       note="Off by default. Crashed units are common - excluded by name."),
    _w("Robot vacuums", "Home tech",
       "roborock OR dyson robot vacuum OR shark robot vacuum", "roborock s5 max", 110, 45,
       min_price=25,
       exclude=["brush only", "filter only", "dock only", "no dock", "no charger",
                "battery only", "spares"],
       note="Batteries and brushes are cheap to replace; docks are not."),
    _w("Coffee machines", "Home tech",
       "sage barista OR gaggia classic OR delonghi espresso", "gaggia classic pro",
       130, 45, enabled=False, min_price=30,
       exclude=["portafilter only", "basket only", "descale", "limescale",
                "leaking", "no pressure", "spares"],
       note="Off by default. Gaggia Classics are endlessly repairable - a good punt."),
    _w("Nail guns & compressors", "Tools",
       "nail gun OR brad nailer OR air compressor", "dewalt brad nailer 18ga", 95, 45,
       min_price=20, conditions=["USED", "NEW", "SELLER_REFURBISHED"],
       exclude=["nails only", "hose only", "fittings only", "toy", "spares"],
       note="Worth having for the panelling - a second-hand brad nailer pays for itself."),
    _w("Laser levels & measuring", "Tools",
       "bosch laser level OR dewalt laser level OR laser measure",
       "bosch green laser level", 70, 45,
       min_price=15, conditions=["USED", "NEW", "SELLER_REFURBISHED"],
       exclude=["mount only", "bracket only", "target only", "tripod only",
                "no battery", "red beam" ],
       note="Green beam is far easier to see indoors - red is excluded."),
    _w("Socket sets & car tools", "Tools",
       "halfords advanced socket set OR torque wrench OR noco jump starter",
       "halfords advanced socket set", 60, 45,
       min_price=10, conditions=["USED", "NEW", "SELLER_REFURBISHED"],
       exclude=["case only", "empty case", "single socket", "one socket", "spares"],
       note="Halfords Advanced sets are lifetime-guaranteed even second-hand."),

    # ---- added in 2.4: beyond tech ---------------------------------------- #
    _w("Consoles - PS5, Xbox, Switch", "Games & media",
       "ps5 console OR playstation 5 console OR xbox series x OR nintendo switch oled",
       "ps5 console disc edition", 220, 40,
       min_price=60,
       exclude=["controller only", "game only", "box only", "skin", "stand", "no controller",
                "no power supply", "banned", "disc drive fault", "hdmi fault", "no hdmi"],
       note="Banned or HDMI-faulty consoles are the trap - excluded by name."),
    _w("Controllers & accessories", "Games & media",
       "dualsense controller OR xbox wireless controller OR switch pro controller",
       "dualsense controller", 30, 40,
       min_price=8,
       exclude=["drift", "stick drift", "shell only", "thumbsticks", "grips", "case only",
                "charging dock only", "faceplate", "buttons only"],
       note="Stick drift is the one thing to check - excluded by name."),
    _w("Games - Switch & PS5", "Games & media",
       "nintendo switch game OR ps5 game", "ps5 game", 25, 40,
       enabled=False, min_price=5, conditions=["USED", "NEW"],
       exclude=["case only", "empty case", "download code", "code only", "digital",
                "no game", "manual only", "insert only"],
       note="Off by default - cheap enough that the postage decides it."),
    _w("LEGO sets", "Games & media",
       "lego set OR lego technic OR lego star wars OR lego icons", "lego technic set", 90, 40,
       min_price=15, conditions=["USED", "NEW"],
       exclude=["minifigure only", "minifigures", "minifig", "instructions only", "box only",
                "incomplete", "parts only", "bulk", "job lot", "1kg", "2kg", "random",
                "compatible", "not lego"],
       note="Incomplete sets and 'compatible' bricks are the traps - excluded by name."),
    _w("Board games", "Games & media",
       "board game OR catan OR ticket to ride OR wingspan OR gloomhaven", "catan board game", 35, 45,
       enabled=False, min_price=8,
       exclude=["missing pieces", "incomplete", "expansion only", "replacement", "parts only"],
       note="Off by default. Always ask if it's complete."),

    _w("Vacuums - Dyson & Shark", "Home & garden",
       "dyson v8 OR dyson v10 OR dyson v11 OR dyson v15 OR shark cordless vacuum", "dyson v11 cordless vacuum", 120, 45,
       min_price=25,
       exclude=["battery only", "head only", "filter only", "tool only", "attachment",
                "no battery", "spares", "wand only", "motorhead only", "dock only"],
       note="Batteries die - a working claim matters more here than most."),
    _w("Air fryers & kitchen", "Home & garden",
       "ninja air fryer OR ninja foodi OR instant pot OR tefal actifry", "ninja air fryer dual zone", 60, 45,
       min_price=15, conditions=["USED", "NEW", "SELLER_REFURBISHED"],
       exclude=["basket only", "lid only", "drawer only", "tray only", "accessories",
                "plate only", "rack only"],
       note=""),
    _w("Stand mixers & coffee grinders", "Home & garden",
       "kitchenaid mixer OR kenwood chef OR sage grinder OR baratza", "kitchenaid artisan mixer", 150, 45,
       min_price=30,
       exclude=["bowl only", "attachment only", "beater", "cover only", "spares", "hook only"],
       note=""),
    _w("Pressure washers & mowers", "Home & garden",
       "karcher pressure washer OR nilfisk pressure washer OR cordless lawnmower OR robot mower",
       "karcher k4 pressure washer", 90, 45,
       min_price=20,
       exclude=["hose only", "lance only", "nozzle only", "no motor", "blade only", "spares",
                "grass box only", "battery only", "charger only"],
       note="Often collection only - check before getting excited."),
    _w("Heaters & dehumidifiers", "Home & garden",
       "meaco dehumidifier OR dehumidifier 12l OR dehumidifier 20l OR oil filled radiator OR dyson hot cool",
       "meaco dehumidifier 12l", 70, 45,
       min_price=15,
       exclude=["filter only", "remote only", "tank only", "spares"],
       note="Damp house - a dehumidifier pays for itself. Prices dip in spring."),
    _w("Office chairs & desks", "Home & garden",
       "herman miller OR steelcase OR ergonomic office chair OR standing desk",
       "herman miller aeron chair", 200, 45,
       enabled=False, min_price=40,
       exclude=["arm only", "arms only", "base only", "wheels only", "castors", "cylinder",
                "frame only", "top only", "spares"],
       note="Off by default - nearly always collection only, but ex-office Aerons go for a fraction of new."),

    _w("Bikes", "Sport & outdoors",
       "hybrid bike OR mountain bike OR gravel bike OR road bike", "specialized sirrus hybrid bike", 250, 45,
       enabled=False, min_price=60,
       exclude=["frame only", "frameset", "wheel only", "wheels", "forks", "saddle", "pedals",
                "helmet", "stand", "rack", "kids", "childs", "child's", "balance bike",
                "20 inch", "24 inch", "12 inch", "16 inch"],
       note="Off by default - collection only, and stolen bikes are a real risk. Ask for proof of purchase."),
    _w("E-scooters & e-bikes", "Sport & outdoors",
       "xiaomi electric scooter OR pure electric scooter OR e-bike OR electric bike",
       "xiaomi electric scooter pro", 250, 45,
       enabled=False, min_price=60,
       exclude=["battery only", "charger only", "tyre", "tube", "spares", "no battery",
                "kids", "toy", "hoverboard"],
       note="Off by default - e-scooters are still not legal on UK public roads, and battery health is unknowable from a listing."),
    _w("Gym & fitness kit", "Sport & outdoors",
       "adjustable dumbbells OR kettlebell OR concept2 rower OR exercise bike OR olympic barbell",
       "bowflex adjustable dumbbells", 120, 45,
       min_price=20,
       exclude=["single dumbbell", "one dumbbell", "collars only", "mat only", "plates only",
                "handle only", "spares"],
       note="Heavy, so mostly collection - but January resolutions go cheap by March."),
    _w("Camping & hiking", "Sport & outdoors",
       "vango tent OR 4 man tent OR osprey rucksack OR down sleeping bag OR trangia",
       "vango 4 man tent", 80, 45,
       min_price=15,
       exclude=["pegs only", "poles only", "footprint only", "carpet only", "porch only",
                "rain cover only", "spares"],
       note=""),
    _w("Golf clubs", "Sport & outdoors",
       "taylormade driver OR callaway driver OR ping driver OR golf irons set", "taylormade driver", 120, 45,
       enabled=False, min_price=25,
       exclude=["headcover", "head cover only", "grip", "grips", "shaft only", "single iron",
                "cover only", "left handed", "junior"],
       note="Off by default. Left-handed excluded - flip that in Specs & words if you are."),

    _w("Guitars", "Music",
       "fender guitar OR gibson guitar OR epiphone guitar OR yamaha guitar OR squier guitar", "fender player stratocaster", 200, 45,
       enabled=False, min_price=40,
       exclude=["strap", "strings", "case only", "gig bag only", "pickup only", "neck only",
                "body only", "pedal", "toy", "3/4 size", "1/2 size", "junior"],
       note="Off by default. A guitar with a twisted neck is firewood - ask about the neck and action."),
    _w("Keyboards & pianos", "Music",
       "digital piano OR yamaha keyboard OR casio keyboard OR roland keyboard",
       "yamaha p45 digital piano", 200, 45,
       enabled=False, min_price=30,
       exclude=["stand only", "pedal only", "cover only", "adapter only", "toy", "kids",
                "keys only", "dead keys", "sticky keys"],
       note="Off by default - heavy, usually collection."),
    _w("DJ & studio kit", "Music",
       "pioneer dj controller OR focusrite scarlett OR studio monitors OR audio technica mic",
       "pioneer ddj-400", 120, 45,
       enabled=False, min_price=25,
       exclude=JUNK["audio"] + ["stand only", "cable", "cover only", "dust cover", "spares"],
       note="Off by default."),

    _w("Watches - Seiko, Casio, Tissot", "Watches & fashion",
       "seiko watch OR casio g-shock OR tissot watch OR citizen watch", "seiko 5 automatic", 90, 45,
       min_price=15,
       exclude=["strap only", "bracelet only", "band only", "link", "links", "box only",
                "bezel only", "dial only", "movement only", "replica", "homage", "fake",
                "not running", "needs battery", "needs service", "parts", "mod"],
       note="Replicas and 'homages' are everywhere - excluded by name, but look at the photos."),
    _w("Trainers", "Watches & fashion",
       "nike trainers uk 9 OR adidas trainers uk 9 OR new balance trainers uk 9", "new balance 574 uk 9", 45, 45,
       enabled=False, min_price=10, conditions=["USED", "NEW"],
       exclude=["laces", "insoles", "box only", "kids", "junior", "infant", "replica", "rep",
                "reps", "unauthorised", "custom"],
       note="Off by default, and 'uk 9' is baked into the query - change it to your size in Specs & words."),
    _w("Sunglasses", "Watches & fashion",
       "ray-ban sunglasses OR oakley sunglasses", "ray-ban wayfarer", 50, 45,
       enabled=False, min_price=10,
       exclude=["case only", "lenses only", "replacement lenses", "arm only", "replica",
                "fake", "style", "inspired"],
       note="Off by default - the replica rate is the highest of anything in here."),

    _w("Pokemon & trading cards", "Collectables",
       "pokemon booster box OR pokemon elite trainer box OR pokemon cards sealed",
       "pokemon elite trainer box", 60, 40,
       enabled=False, min_price=10, conditions=["NEW"],
       exclude=["proxy", "custom", "fake", "reprint", "bulk", "random", "mystery", "opened",
                "empty", "resealed", "code cards"],
       note="Off by default - resealed boxes are a known scam. New only, and still look hard."),

    _w("Roof boxes & car kit", "Car",
       "thule roof box OR roof bars OR boot liner OR dash cam hardwire kit", "thule roof box", 80, 45,
       min_price=10,
       exclude=["key only", "keys only", "clips only", "bracket only", "parts", "spares",
                "feet only", "fitting kit only"],
       note="For the Polo. Roof boxes go cheap after the summer holidays."),
]


STARTER_CONFIG = {
    "marketplace": "EBAY_GB",
    "currency": "GBP",
    "poll_interval_minutes": 40,
    "ebay_daily_call_budget": 4500,
    "min_seller_feedback_pct": 90.0,
    "min_seller_feedback_score": 5,
    "baseline_sample_size": 100,
    "baseline_max_age_hours": 12,
    "quality_mode": "balanced",
    "dark": True,
    "global_exclude_terms": DEFAULT_CONFIG["global_exclude_terms"],
    "working_terms": DEFAULT_CONFIG["working_terms"],
    "trusted_conditions": DEFAULT_CONFIG["trusted_conditions"],
    "banned_conditions": DEFAULT_CONFIG["banned_conditions"],
    "import_tells": IMPORT_TELLS,
    "auction_ending_within_hours": 12,
    "refurbished_discount_allowance": 15,
    "cex_grades": DEFAULT_CONFIG["cex_grades"],
    "cex_delivery_charge": DEFAULT_CONFIG["cex_delivery_charge"],
    "cex_local_stores": DEFAULT_CONFIG["cex_local_stores"],
    "local_towns": DEFAULT_CONFIG["local_towns"],
    "shop_cache_hours": 6,
    "cashconverters_pages": 2,
    "shopify_stores": [],
    "shopify_max_pages": 8,
    "hukd_tags": [],
    "market_sources": dict(DEFAULT_CONFIG["market_sources"]),
    "market_min_sample": 5,
    "sites": dict(DEFAULT_CONFIG["sites"]),
    "catalogue_version": CATALOGUE_VERSION,
    "watches": WATCH_CATALOGUE,
}


