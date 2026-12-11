"""
Deal Hunter - like-for-like pricing and price history.

The market price a watch is scored against is an average for the whole watch:
every "laptop i5" there is. That is a fair yardstick for a narrow watch and a
blunt one for a broad watch, where a five-year-old model at its normal price
looks like a bargain next to the average of everything.

This module prices the exact model instead, where it can:

  model_key()    reads the model out of a listing title ("Lenovo T480",
                 "RTX 3060 Ti", "WH-1000XM4").
  ModelPricer    asks eBay for live Buy It Now listings of that one model -
                 by eBay's own product id when the listing has one, otherwise
                 by the model's name - and keeps what it finds. Every sample
                 is stored, so the price of a model builds a history.

Two honest limits. These are asking prices of listings that are live now;
eBay's Browse API does not give sold prices to an app like this. And a title
that names no model (a guitar, a tent) cannot be priced this way, so it stays
scored against the watch's average as before.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone

from . import core

# --------------------------------------------------------------------------- #
# reading a model out of a title
# --------------------------------------------------------------------------- #

BRANDS = (
    "acer", "akai", "alienware", "amazon", "amd", "anker", "apple", "asus", "audio-technica",
    "baratza", "beats", "benq", "bosch", "bose", "bowflex", "brother", "callaway", "canon",
    "casio", "citizen", "corsair", "crucial", "dell", "delonghi", "denon", "dewalt", "dji",
    "dyson", "einhell", "epiphone", "epson", "fender", "fiio", "fitbit", "focusrite", "fujifilm",
    "gaggia", "garmin", "gibson", "gigabyte", "google", "gopro", "halfords", "hikoki", "hp",
    "huawei", "insta360", "intel", "jbl", "karcher", "kenwood", "keychron", "kingston",
    "kitchenaid", "kobo", "lego", "lenovo", "lg", "logitech", "makita", "marantz", "meaco",
    "microsoft", "mikrotik", "milwaukee", "msi", "netgear", "nextbase", "nikon", "nilfisk",
    "ninja", "nintendo", "noco", "nvidia", "oakley", "olympus", "onkyo", "oneplus", "osprey",
    "panasonic", "philips", "ping", "pioneer", "qnap", "razer", "rega", "roborock", "roland",
    "ryobi", "sage", "samsung", "sandisk", "seagate", "seiko", "sennheiser", "shark", "sigma",
    "sonos", "sony", "squier", "steelcase", "synology", "tado", "tamron", "taylormade",
    "technics", "tefal", "thule", "tissot", "titleist", "toshiba", "tp-link", "ubiquiti",
    "vango", "wd", "xiaomi", "yamaha", "zotac",
)
_BRAND_SET = set(BRANDS)

# A one- or two-digit number only means a model straight after one of these:
# "iPhone 13", "Hero 9", "Surface Pro 7", "Pi 4". Anywhere else it is a size,
# a count or a Windows version.
LINE_WORDS = {
    "iphone", "ipad", "pixel", "series", "hero", "pi", "mini", "air", "pro", "mavic",
    "watch", "note", "quest", "dot", "show", "beam", "charge", "flip", "boom", "megaboom",
    "xtreme", "go", "kindle", "paperwhite", "clara", "deck", "playstation", "reno",
    "edge", "fenix", "forerunner", "venu", "versa", "sense", "one", "arc", "move", "roam",
    "quietcomfort", "qc", "momentum", "era",
}

# Words after the model that change what it is, and what it costs.
VARIANT_WORDS = {
    "pro", "max", "plus", "ultra", "mini", "ti", "super", "xt", "lite", "fe", "oled",
    "slim", "digital", "se", "xl", "carbon", "nano", "extreme", "micro", "tiny", "sff",
    "tower", "evo", "air", "absolute", "animal", "detect", "motorhead", "outsize",
}

_UNITS = ("gb|tb|mb|kb|hz|khz|mhz|ghz|w|kw|v|mv|mah|ah|wh|mm|cm|m|km|in|inch|ft|k|p|mp|fps|"
          "l|ml|kg|g|lb|oz|rpm|bit|x|pc|pcs|pk|st|nd|rd|th|ga|nm|ms|db|ohm|lm|bar|psi|mph|"
          "cc|hp|a|c|hr|hrs|min|mins|yr|yrs|core|cores|cell|way|man|person|piece|port|bay")
_SPEC_RE = re.compile(rf"^\d+(?:\.\d+)?(?:{_UNITS})$")
_NOT_MODEL_RE = re.compile(
    r"^(?:x\d+|\d+x\d*|ip[x\d]\d?|cat\d\w?|rj\d+|mp[34]|h26[45]|hdr\d*|usb\d\w*|wifi\d\w?|"
    r"wi-?fi\d\w?|ddr\d\w?|lpddr\d\w?|pc\d\w*|cl\d+|uk\d+|eu\d+|us\d+|win\d+\w*|w1[01]\w?|"
    r"x64|x86|\d+in\d+|m2|sata\d?|gen\d+|mk\d+|v\d\.\d|no\d+|\d+pin|\d+core|365|"
    r"type-?c|lga\d+|am[2-5]|fm\d|\d+(?:st|nd|rd|th))$")
_CPU_TOKEN_RE = re.compile(
    r"^(?:i[3579]|i[3579]-?\d{3,5}[a-z]{0,2}\d?|\d{4,5}(?:u|h|hs|hx|hq|k|kf|f|t|g\d|y|p|x|xt|x3d|g|ge)|"
    r"n\d{4}|m\d-\d\w+|e\d-\d+\w*|r[3579])$")
# What follows a bare number when it is a quantity rather than a model.
_UNIT_WORDS = {
    "gb", "tb", "mb", "hz", "w", "watt", "watts", "v", "volt", "volts", "mah", "ah", "mm",
    "cm", "inch", "inches", "in", "ft", "piece", "pieces", "pcs", "pack", "litre", "litres",
    "l", "ml", "kg", "g", "lumens", "day", "days", "month", "months", "year", "years",
    "hour", "hours", "hrs", "mins", "minutes", "cycles", "cycle", "x", "rpm", "mph", "psi",
    "bar", "man", "person", "berth", "way", "port", "bay", "bit", "core", "cell", "shots",
    "games", "cards", "discs", "disc", "player", "players", "nits", "ppi", "dpi", "mp",
    "megapixel", "megapixels", "fps", "channel", "ohm", "db", "keys", "key", "speed",
}
_STORAGE_SIZES = {"32", "64", "120", "128", "240", "250", "256", "480", "500", "512", "960",
                  "1000", "1024", "2000", "2048", "4000"}
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[-.][a-z0-9]+)*\+?")
# "8/256", "1920 x 1080", "12/2023", "95%" - numbers that are never a model
_NUMBER_NOISE_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:/|x|×)\s*\d+(?:\.\d+)?(?:\s*(?:/|x|×)\s*\d+)*"
                              r"|\d+(?:\.\d+)?\s*(?:%|°|\"|''|\u201d|\u2033)|£\s*\d+(?:\.\d+)?", re.I)


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _year(tok: str) -> bool:
    return tok.isdigit() and len(tok) == 4 and 1990 <= int(tok) <= 2035


def _model_token(tokens: list[str], i: int) -> str | None:
    """The model this token stands for, or None. Returns the text to search
    for ("t480", "wh-1000xm4", "iphone 13")."""
    tok = tokens[i].rstrip("+")
    if not any(c.isdigit() for c in tok):
        return None
    flat = _squash(tok)
    if _SPEC_RE.match(flat) or _NOT_MODEL_RE.match(tok) or _NOT_MODEL_RE.match(flat):
        return None
    if _CPU_TOKEN_RE.match(tok) or _CPU_TOKEN_RE.match(flat):
        return None
    if re.fullmatch(r"\d+(?:\.\d+)+", tok):
        return None                                    # 15.6, 3.0, 2.4.1
    if "-" in tok and all(_SPEC_RE.match(part) or (part.isdigit() and len(part) <= 2)
                          for part in tok.split("-") if any(c.isdigit() for c in part)):
        return None                                    # poe-60w, 18v-55, 2-in-1
    nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
    prev = tokens[i - 1] if i else ""
    if tok.isdigit():
        if _year(tok) or nxt in _UNIT_WORDS or prev in ("x", "of", "size", "uk", "qty", "windows",
                                                        "win", "office", "ios", "android", "macos"):
            return None
        if len(tok) <= 2:
            return f"{prev} {tok}" if prev in LINE_WORDS else None
        if len(tok) > 6 or tok in _STORAGE_SIZES:
            return None
        return tok
    if len(flat) < 2 or len(flat) > 14:
        return None
    if not any(c.isalpha() for c in flat):
        return None
    return tok


def model_key(title: str) -> dict | None:
    """The model a listing title names.

    {"core":  the model with its variant words, squashed: "t480", "3060ti",
              "wh1000xm4", "iphone13promax". Two titles are the same model
              when their cores are equal.
     "brand": "lenovo" or "" when the title names none we know.
     "label": how to show it and search for it: "Lenovo T480".}

    None when the title names no model. Sizes, specs, years, processor
    numbers and the like are passed over; if a processor number is the only
    model-like thing in the title (a bare CPU, or a laptop sold by its chip)
    that is used.
    """
    low = _NUMBER_NOISE_RE.sub(" ", (title or "").lower().replace("‑", "-"))
    tokens = _TOKEN_RE.findall(low)
    if not tokens:
        return None
    brand = next((t for t in tokens if t in _BRAND_SET), "")

    found, at = None, -1
    for i in range(len(tokens)):
        found = _model_token(tokens, i)
        if found:
            at = i
            break
    if not found:
        # nothing else: a processor number is better than no model at all
        for i, tok in enumerate(tokens):
            flat = _squash(tok)
            if len(flat) >= 5 and any(c.isalpha() for c in flat) and _CPU_TOKEN_RE.match(tok):
                found, at = tok, i
                break
    if not found:
        return None

    variants = []
    for tok in tokens[at + 1:at + 4]:
        if tok in VARIANT_WORDS:
            variants.append(tok)
        else:
            break
    words = [found] + variants
    core_key = _squash("".join(words))
    if len(core_key) < 2:
        return None
    shown = " ".join(w.upper() if any(c.isdigit() for c in w) and " " not in w else w.title()
                     for w in words)
    label = (brand.title() + " " if brand and brand not in found else "") + shown
    if brand in ("hp", "lg", "wd", "msi", "jbl", "dji", "amd"):
        label = label.replace(brand.title() + " ", brand.upper() + " ", 1)
    for plain, proper in (("Iphone", "iPhone"), ("Ipad", "iPad"), ("Playstation", "PlayStation"),
                          ("Gopro", "GoPro"), ("Lego", "LEGO"), ("Dewalt", "DeWalt")):
        label = label.replace(plain, proper)
    return {"core": core_key, "brand": brand, "label": label.strip()}


def same_model(title: str, core_key: str) -> bool:
    key = model_key(title)
    return bool(key) and key["core"] == core_key


def sold_url(query: str) -> str:
    """eBay UK's own page of what this has actually sold for. The API cannot
    give sold prices; the website shows them to anyone."""
    return ("https://www.ebay.co.uk/sch/i.html?_nkw=" + urllib.parse.quote_plus(query)
            + "&LH_Sold=1&LH_Complete=1&LH_PrefLoc=1")


def _matched_alternative(title: str, watch: dict) -> str:
    """The alternative of the watch's query this title satisfies ("laptop i5"
    out of "laptop i5 OR i7 OR ryzen"), longest first. It goes into the model
    search so the sample stays inside what the watch is about: "PS5" on a
    controller watch must not be priced against consoles."""
    alts = sorted(core.cex_queries(watch.get("query") or ""), key=len, reverse=True)
    for alt in alts:
        words = alt.split()
        if words and core.title_has_all(title, words):
            return alt
    return ""


def model_query(title: str, watch: dict, key: dict) -> str:
    """The eBay search that samples this model: brand, model, then whatever
    words of the watch's own query the listing matched."""
    words = []
    for part in ((key["brand"] or ""), key["label"].lower().replace(key["brand"], "", 1)
                 if key["brand"] else key["label"].lower(),
                 _matched_alternative(title, watch),
                 " ".join(watch.get("require_terms") or [])):
        for w in part.lower().split():
            if w and w not in words and _squash(w) not in {_squash(x) for x in words}:
                words.append(w)
    return " ".join(words)


# --------------------------------------------------------------------------- #
# storage
# --------------------------------------------------------------------------- #

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_prices (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ref     TEXT NOT NULL,      -- "epid:123" or the search that was run
    label   TEXT,
    ts      TEXT NOT NULL,
    avg     REAL,               -- NULL: looked, too few comparables
    lo      REAL,
    hi      REAL,
    n       INTEGER,
    sample  TEXT                -- JSON [[total, ram_gb, storage_gb], ...]
);
CREATE INDEX IF NOT EXISTS idx_model_prices_ref ON model_prices(ref, ts);
CREATE TABLE IF NOT EXISTS price_points (
    item_id TEXT NOT NULL,
    ts      TEXT NOT NULL,
    total   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_price_points_item ON price_points(item_id, ts);
"""

DEMO_REF = "demo:"


def note_price(conn, item_id: str, total: float, *, was: float | None = None,
               first_seen: str = "", ts: str = "") -> None:
    """Record what a listing costs now, if that is news. `was` is the price
    already on its row: when it differs, and the listing has no history yet,
    the old price goes in first (dated when the listing was first seen)."""
    ts = ts or core.now_utc()
    last = conn.execute("SELECT total FROM price_points WHERE item_id=? ORDER BY ts DESC, rowid DESC "
                        "LIMIT 1", (item_id,)).fetchone()
    if last is None and was is not None and abs(was - total) >= 0.01 and was > 0:
        conn.execute("INSERT INTO price_points (item_id, ts, total) VALUES (?,?,?)",
                     (item_id, first_seen or ts, was))
        last = {"total": was}
    if last is None or abs(last["total"] - total) >= 0.01:
        conn.execute("INSERT INTO price_points (item_id, ts, total) VALUES (?,?,?)",
                     (item_id, ts, total))


def backfill_model_keys(conn) -> int:
    """Rows saved before 2.9 have no model on them. Read it off their titles
    once, so "lowest seen" has the listings that were already there."""
    rows = conn.execute("SELECT item_id, title FROM items WHERE model_key IS NULL").fetchall()
    for row in rows:
        key = model_key(row["title"] or "")
        conn.execute("UPDATE items SET model_key=?, model_label=? WHERE item_id=?",
                     (key["core"] if key else "", key["label"] if key else "", row["item_id"]))
    if rows:
        conn.commit()
    return len(rows)


def _stats_for(sample: list, specs: dict, need: int) -> tuple[dict | None, str]:
    """Market figures from a stored sample, narrowed to the listing's own RAM
    and storage when enough of the sample states the same. Returns
    (stats, "16GB / 512GB" or "")."""
    want_ram, want_sto = specs.get("ram_gb"), specs.get("storage_gb")
    if want_ram or want_sto:
        narrow = [row[0] for row in sample
                  if (not want_ram or row[1] == want_ram) and (not want_sto or row[2] == want_sto)]
        stats = core.market_stats(narrow) if len(narrow) >= need else None
        if stats and stats["n"] >= need:
            bits = [f"{v:g}GB" if v < 1024 else f"{v / 1024:g}TB" for v in (want_ram, want_sto) if v]
            return stats, " / ".join(bits)
    stats = core.market_stats([row[0] for row in sample])
    return (stats if stats and stats["n"] >= need else None), ""


class ModelPricer:
    """Prices one model at a time, from the saved sample when there is a fresh
    one and from eBay when there is not - up to a fixed number of eBay calls a
    scan, because every call comes out of the same daily allowance the hunt
    uses."""

    def __init__(self, conn, cfg: dict, client=None):
        self.conn = conn
        self.cfg = cfg
        self.client = client
        self.left = max(0, int(cfg.get("model_lookups_per_scan", 40) or 0)) if client else 0
        self.max_age = float(cfg.get("model_price_max_age_hours", 48) or 48)
        self.need = int(cfg.get("market_min_sample", 5) or 5)
        self.lookups = 0
        self.stopped = False

    # -- saved samples ---------------------------------------------------- #
    def _saved(self, ref: str):
        row = self.conn.execute(
            "SELECT ts, avg, sample, label FROM model_prices WHERE ref=? ORDER BY ts DESC, id DESC LIMIT 1",
            (ref,)).fetchone()
        if not row:
            return None
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(row["ts"])).total_seconds()
        except ValueError:
            return None
        if age > self.max_age * 3600:
            return None
        try:
            sample = json.loads(row["sample"] or "[]")
        except ValueError:
            sample = []
        return sample                    # [] means "looked, nothing usable"

    def _save(self, ref: str, label: str, sample: list) -> None:
        stats = core.market_stats([row[0] for row in sample]) if len(sample) >= self.need else None
        if stats and stats["n"] < self.need:
            stats = None
        self.conn.execute(
            "INSERT INTO model_prices (ref, label, ts, avg, lo, hi, n, sample) VALUES (?,?,?,?,?,?,?,?)",
            (ref, label, core.now_utc(), stats["avg"] if stats else None,
             stats["lo"] if stats else None, stats["hi"] if stats else None,
             stats["n"] if stats else 0, json.dumps(sample if stats else [])))
        self.conn.commit()

    # -- a fresh sample from eBay ----------------------------------------- #
    def _fetch(self, ref: str, query: str, watch: dict, excludes: list, core_key: str) -> list | None:
        """Live Buy It Now listings of one model, cleaned the same way the
        watch's own market sample is. None when eBay could not be asked."""
        filters = core.build_filters(watch, self.cfg, for_baseline=True)
        limit = int(self.cfg.get("baseline_sample_size", 100) or 100)
        try:
            if ref.startswith("epid:"):
                raw = self.client.search("", filters, limit=limit, epid=ref[5:])
            else:
                raw = self.client.search(query, filters, limit=limit,
                                         category_ids=watch.get("category_ids"))
        except core.EbayError as exc:
            if core.is_auth_error(exc):
                # out of allowance, or the keys have gone: no more lookups this
                # scan - the hunt itself will report the reason
                self.stopped = True
            core.log(f"  ! like-for-like price for '{query or ref}' failed: {exc}")
            return None
        finally:
            self.left -= 1
            self.lookups += 1
        required = watch.get("require_terms") or []
        sample = []
        for item in raw:
            rec = core.normalise(item)
            if not ref.startswith("epid:") and not same_model(rec["title"], core_key):
                continue
            if not core._comparable(rec, watch, self.cfg, excludes,
                                    [] if ref.startswith("epid:") else required):
                continue
            specs = rec.get("specs") or {}
            sample.append([rec["total"], specs.get("ram_gb") or 0, specs.get("storage_gb") or 0])
        return sample

    # -- the question ----------------------------------------------------- #
    def price(self, rec: dict, watch: dict, excludes: list, *, may_fetch: bool = True) -> dict | None:
        """The like-for-like market price for one listing, or None.

        {"avg", "lo", "hi", "n", "sources", "ref", "label"}
        """
        if not self.cfg.get("model_pricing", True):
            return None
        key = model_key(rec.get("title", ""))
        tries = []
        if rec.get("epid"):
            tries.append((f"epid:{rec['epid']}", "", key["core"] if key else "",
                          key["label"] if key else rec["title"][:40]))
        if key:
            query = model_query(rec["title"], watch, key)
            tries.append((query, query, key["core"], key["label"]))
        specs = rec.get("specs") or {}
        if "ram_gb" not in specs and "storage_gb" not in specs:
            specs = core.parse_specs(rec.get("title", ""))
        for ref, query, core_key, label in tries:
            sample = self._saved(ref)
            if sample is None:
                if not (may_fetch and self.client and self.left > 0 and not self.stopped):
                    continue
                sample = self._fetch(ref, query, watch, excludes, core_key)
                if sample is None:
                    continue
                self._save(ref, label, sample)
            stats, narrowed = _stats_for(sample, specs, self.need) if sample else (None, "")
            if stats:
                return {"avg": stats["avg"], "lo": stats["lo"], "hi": stats["hi"], "n": stats["n"],
                        "sources": f"eBay {stats['n']}", "ref": ref,
                        "label": label + (f" {narrowed}" if narrowed else "")}
        return None


# --------------------------------------------------------------------------- #
# what the dashboard shows
# --------------------------------------------------------------------------- #

def dashboard_extras(conn, items: list[dict], feed_labels: list[str]) -> dict:
    """Adds to each live item what is known about its price over time, and
    returns the per-model market history the page draws.

    On each item:
      price_points  [{ts, total}, ...] when its own price has changed
      seen          {n, low, low_ts, low_src} - other listings of the same
                    model this app has recorded under the same watch (feeds
                    against feeds, the rest against the rest)
      sold_url      eBay's sold-listings page for the model
    """
    live = {i["item_id"]: i for i in items}
    points: dict[str, list] = {}
    for row in conn.execute("SELECT item_id, ts, total FROM price_points ORDER BY ts ASC, rowid ASC"):
        if row["item_id"] in live:
            points.setdefault(row["item_id"], []).append({"ts": row["ts"], "total": row["total"]})
    for item_id, pts in points.items():
        if len(pts) > 1:
            live[item_id]["price_points"] = pts[-12:]

    feeds = set(feed_labels)
    seen: dict[tuple, dict] = {}
    for row in conn.execute(
            "SELECT item_id, watch, source, model_key, total, first_seen FROM items "
            "WHERE COALESCE(model_key, '') != '' AND total > 0 AND source != 'eBay auction'"):
        group = (row["watch"], row["model_key"], row["source"] in feeds)
        seen.setdefault(group, []).append(
            (row["total"], row["first_seen"], row["source"], row["item_id"]))
    for item in items:
        if not item.get("model_key"):
            continue
        if item.get("model_label"):
            item["sold_url"] = sold_url(item["model_label"])
        demo = str(item["item_id"]).startswith("demo-")
        others = [s for s in seen.get((item["watch"], item["model_key"],
                                       item.get("source") in feeds), [])
                  if s[3] != item["item_id"] and str(s[3]).startswith("demo-") == demo]
        if others:
            low = min(others)
            item["seen"] = {"n": len(others), "low": low[0], "low_ts": low[1], "low_src": low[2]}

    refs = {i.get("model_ref") for i in items if i.get("model_ref")}
    history: dict[str, list] = {}
    if refs:
        for row in conn.execute("SELECT ref, ts, avg, lo, hi, n FROM model_prices "
                                "WHERE avg IS NOT NULL ORDER BY ts ASC, id ASC"):
            if row["ref"] in refs:
                history.setdefault(row["ref"], []).append(
                    {"ts": row["ts"], "avg": row["avg"], "lo": row["lo"], "hi": row["hi"],
                     "n": row["n"]})
    return {ref: pts[-60:] for ref, pts in history.items()}


def clear(conn, *, everything: bool = False) -> None:
    """For "Clear all saved listings": the per-listing price points go with
    the listings; model price history is real market data and is kept, apart
    from the demo's."""
    conn.execute("DELETE FROM price_points")
    if everything:
        conn.execute("DELETE FROM model_prices")
    else:
        conn.execute("DELETE FROM model_prices WHERE ref LIKE ?", (DEMO_REF + "%",))


def prune(conn, days: int = 400) -> None:
    """Keep the tables from growing for ever: price points of listings long
    gone, and model samples (not the figures) older than a fortnight."""
    now = datetime.now(timezone.utc)
    conn.execute("DELETE FROM price_points WHERE ts < ?",
                 ((now - timedelta(days=days)).isoformat(timespec="seconds"),))
    conn.execute("UPDATE model_prices SET sample='[]' WHERE ts < ? AND sample != '[]' AND avg IS NOT NULL",
                 ((now - timedelta(days=14)).isoformat(timespec="seconds"),))
