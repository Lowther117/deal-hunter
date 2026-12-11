"""
The other places the app can search, beyond eBay and CeX.

Every function here returns records in the same shape core.normalise() makes,
so the UK check, condition gates, spec filters, scoring and storage in
core.process_records() apply unchanged. Two kinds:

  SHOPS  - Back Market, musicMagpie, Cash Converters. Searched per watch, like
           CeX, through the endpoints their own websites use (all answered a
           plain request with no key or login in September 2026). Tested,
           graded stock with a returns policy, so they are treated like eBay
           Refurbished: condition trusted, discount bar lowered by the
           refurbished allowance.

           Shops on Shopify or WooCommerce (Reboxed, Hoxton Macs, UR, Stock
           Must Go, Cash Generator, Harrison Cameras, The iOutlet, and any
           you add) publish their whole catalogue as JSON. That is read a few
           times a day and every watch is matched against it.

  FEEDS  - HotUKDeals (RSS) and r/hardwareswapuk (Reddit's public JSON). There
           is no search, so each feed is fetched once per scan and every item
           is matched against every enabled watch. They land on the Feeds tab
           rather than in the main table: a HotUKDeals post is a new-item
           price, not a used listing, and a Reddit post is a person, not a
           shop.

Shop results are cached in memory for `shop_cache_hours` (default 6), so an
automatic scan every 40 minutes does not hit three shops with a few hundred
requests each time - they only change slowly.

None of these is a published API. If one changes shape, its Test button on
the Settings tab says so, and that source is skipped until it is fixed -
nothing else in the app is affected.
"""

from __future__ import annotations

import html
import json
import re
import time
import zlib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from xml.etree import ElementTree

from . import __version__
from .core import (CEX_USER_AGENT, CexError, EbayError, _open, cex_queries, is_relevant, log,
                   money, parse_specs, title_has_all)

BROWSER_HEADERS = {
    "User-Agent": CEX_USER_AGENT,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-GB,en;q=0.9",
}


class SourceError(CexError):
    """Same semantics as CexError: `fatal` means skip this source for the rest
    of the scan rather than failing on every watch."""


def _get_json(url: str, *, data: bytes | None = None, headers: dict | None = None,
              label: str = "site", timeout: int = 30):
    req = urllib.request.Request(url, data=data, headers={**BROWSER_HEADERS, **(headers or {})})
    try:
        return _open(req, timeout=timeout, label=label)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise SourceError(f"{label} refused the request (HTTP {exc.code}): {detail}",
                          code=exc.code, fatal=exc.code in (401, 403, 429)) from exc
    except EbayError as exc:
        raise SourceError(str(exc), fatal=exc.fatal) from exc


def _get_text(url: str, *, label: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={**BROWSER_HEADERS,
                                               "Accept": "application/rss+xml, text/xml, */*"})
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raise SourceError(f"{label} refused the request (HTTP {exc.code}).",
                              code=exc.code, fatal=exc.code in (401, 403, 429)) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt == 2:
                raise SourceError(f"Network problem reaching {label}: "
                                  f"{getattr(exc, 'reason', exc)}", fatal=True) from exc
            time.sleep(2)


def _base_record(item_id: str, title: str, price: float, url: str, *, shipping: float = 0.0,
                 condition: str, image: str = "", seller: str, location: str = "GB",
                 why: str, categories: str = "", specs: dict | None = None,
                 trusted: bool = True) -> dict:
    price = money(price)
    shipping = money(shipping)
    return {
        "country": "GB", "bid_count": 0, "is_auction": False, "ends": "",
        "item_id": item_id, "title": title.strip(), "price": price, "shipping": shipping,
        "total": round(price + shipping, 2), "currency": "GBP",
        "free_shipping": shipping == 0.0, "condition": condition, "url": url,
        "image": image, "seller_name": seller, "seller_pct": 100.0 if trusted else 0.0,
        "seller_score": 0, "location": location, "buying_options": "FIXED_PRICE",
        "categories": categories, "trusted_source": trusted, "quality_why": why,
        "specs": specs if specs is not None else parse_specs(title),
    }


def _local(cfg: dict, text: str) -> str:
    towns = cfg.get("local_towns") or cfg.get("cex_local_stores") or []
    return next((t for t in towns if t.lower() in (text or "").lower()), "")


# In-memory cache for shop searches: (source, query, floor, cap, limit) -> (ts, records)
_CACHE: dict[tuple, tuple[float, list[dict]]] = {}


def _cached(source: str, watch: dict, cfg: dict, fetch):
    key = (source, watch.get("query", ""), watch.get("min_price") or 0, watch.get("max_price") or 0,
           watch.get("result_limit", 100))
    ttl = float(cfg.get("shop_cache_hours", 6) or 0) * 3600
    hit = _CACHE.get(key)
    if hit and ttl and time.time() - hit[0] < ttl:
        return [dict(r, specs=dict(r.get("specs") or {})) for r in hit[1]]
    records = fetch()
    _CACHE[key] = (time.time(), records)
    return [dict(r, specs=dict(r.get("specs") or {})) for r in records]


# --------------------------------------------------------------------------- #
# Back Market
# --------------------------------------------------------------------------- #

BACKMARKET_SEARCH = "https://search.backmarket.co.uk/1/indexes/{index}/query"
BACKMARKET_INDEX = "prod_index_backbox_model_price_asc_en-gb"


def search_backmarket(watch: dict, cfg: dict) -> list[dict]:
    """Back Market's Algolia index, via the proxy on its own domain. The proxy
    adds the credentials itself - a request with no key at all is answered."""
    return _cached("backmarket", watch, cfg, lambda: _backmarket(watch, cfg))


def _backmarket(watch: dict, cfg: dict) -> list[dict]:
    index = cfg.get("backmarket_index") or BACKMARKET_INDEX
    numeric = []
    if watch.get("min_price"):
        numeric.append(f"price>={int(watch['min_price'])}")
    if watch.get("max_price"):
        numeric.append(f"price<={int(watch['max_price'])}")
    seen, out = set(), []
    for q in cex_queries(watch["query"]):
        body = json.dumps({"query": q, "hitsPerPage": min(int(watch.get("result_limit", 100)), 200),
                           "distinct": 1, "numericFilters": numeric,
                           "attributesToHighlight": []}).encode("utf-8")
        payload = _get_json(BACKMARKET_SEARCH.format(index=index), data=body,
                            headers={"Content-Type": "application/json",
                                     "Origin": "https://www.backmarket.co.uk",
                                     "Referer": "https://www.backmarket.co.uk/"},
                            label="Back Market")
        hits = payload.get("hits") if isinstance(payload, dict) else None
        if hits is None:
            raise SourceError("Back Market's search gave an unexpected reply.", fatal=True)
        for hit in hits:
            if int(hit.get("stockRaw") or 0) <= 0:
                continue
            lid = str(hit.get("listingID") or hit.get("id") or "")
            if not lid or lid in seen:
                continue
            seen.add(lid)
            link = (hit.get("link_grade_v2") or {}).get("href") or ""
            if link.startswith("/"):
                link = "https://www.backmarket.co.uk" + link
            grade = hit.get("backbox_grade_label") or "Refurbished"
            warranty = int(hit.get("warranty") or 0) or 12
            rec = _base_record(
                f"bm-{lid}", hit.get("title") or "", hit.get("price") or 0, link,
                condition=f"Back Market - {grade}", image=hit.get("image1") or "",
                seller="Back Market", location="Back Market (UK delivery)",
                why=f"{grade} - Back Market refurbished, {warranty}-month warranty, 30-day returns",
                categories=hit.get("category_3") or "")
            if hit.get("brand_clean"):
                rec["specs"]["brand"] = str(hit["brand_clean"])
            out.append(rec)
        time.sleep(0.2)
    return out


# --------------------------------------------------------------------------- #
# musicMagpie
# --------------------------------------------------------------------------- #

MUSICMAGPIE_SEARCH = "https://search.musicmagpie.co.uk/api//search"
MUSICMAGPIE_PRODUCT = "https://www.musicmagpie.co.uk/store/products/{slug}/"
MUSICMAGPIE_IMAGES = "https://www.musicmagpie.co.uk/store"


def search_musicmagpie(watch: dict, cfg: dict) -> list[dict]:
    """The search service behind the musicMagpie store. Each product carries
    its variants (one per condition grade); the cheapest one in stock wins."""
    return _cached("musicmagpie", watch, cfg, lambda: _musicmagpie(watch, cfg))


def _musicmagpie(watch: dict, cfg: dict) -> list[dict]:
    seen, out = set(), []
    cap = watch.get("max_price")
    floor = watch.get("min_price") or 0
    for q in cex_queries(watch["query"]):
        url = MUSICMAGPIE_SEARCH + "?" + urllib.parse.urlencode(
            {"Query": q, "MaxResults": min(int(watch.get("result_limit", 100)), 100)})
        payload = _get_json(url, label="musicMagpie",
                            headers={"Origin": "https://www.musicmagpie.co.uk",
                                     "Referer": "https://www.musicmagpie.co.uk/store/"})
        docs = payload.get("docs") if isinstance(payload, dict) else None
        if docs is None:
            raise SourceError("musicMagpie's search gave an unexpected reply.", fatal=True)
        for doc in docs:
            pid = str(doc.get("id") or "")
            if not pid or pid in seen:
                continue
            best = None
            for v in doc.get("variants") or []:
                if not v.get("in_stock") or int(v.get("total_on_hand") or 0) <= 0:
                    continue
                price = money(v.get("price"))
                if price <= 0 or (cap and price > cap) or price < floor:
                    continue
                if best is None or price < best[0]:
                    grade = next((o.get("name") for o in v.get("option_values") or []
                                  if o.get("option_type_name") == "condition"), "") or ""
                    best = (price, grade)
            if best is None:
                continue
            seen.add(pid)
            images = (doc.get("master") or {}).get("images") or []
            image = images[0].get("small_url", "") if images else ""
            if image.startswith("/"):
                image = MUSICMAGPIE_IMAGES + image
            grade = (best[1].replace("_", " ").title() or "Refurbished")
            props = {p.get("property_name"): p.get("value") for p in doc.get("product_properties") or []}
            rec = _base_record(
                f"mm-{pid}", doc.get("name") or "", best[0],
                MUSICMAGPIE_PRODUCT.format(slug=doc.get("slug") or pid),
                condition=f"musicMagpie - {grade}", image=image, seller="musicMagpie",
                location="musicMagpie (free UK delivery)",
                why=f"{grade} - musicMagpie refurbished, 12-month warranty")
            if props.get("Brand Name"):
                rec["specs"]["brand"] = str(props["Brand Name"])
            out.append(rec)
        time.sleep(0.2)
    return out


# --------------------------------------------------------------------------- #
# Cash Converters
# --------------------------------------------------------------------------- #

CASHCONVERTERS_SEARCH = "https://www.cashconverters.co.uk/c3api/search/results"
CASHCONVERTERS_SITE = "https://www.cashconverters.co.uk"


def search_cashconverters(watch: dict, cfg: dict) -> list[dict]:
    """Cash Converters' own listing API - 24 a page, newest first. Store stock
    marked collection-only is skipped unless the store is one of your
    `local_towns`, because a bargain in Torquay is not a bargain."""
    return _cached("cashconverters", watch, cfg, lambda: _cashconverters(watch, cfg))


def _cashconverters(watch: dict, cfg: dict) -> list[dict]:
    seen, out = set(), []
    cap = watch.get("max_price")
    floor = watch.get("min_price") or 0
    pages = int(cfg.get("cashconverters_pages", 2) or 2)
    for q in cex_queries(watch["query"]):
        for page in range(1, pages + 1):
            url = CASHCONVERTERS_SEARCH + "?" + urllib.parse.urlencode(
                {"Sort": "newest", "page": page, "query": q})
            payload = _get_json(url, label="Cash Converters",
                                headers={"Referer": CASHCONVERTERS_SITE + "/shop"})
            value = (payload or {}).get("Value") if isinstance(payload, dict) else None
            if not isinstance(value, dict):
                raise SourceError("Cash Converters' search gave an unexpected reply.", fatal=True)
            items = ((value.get("ProductList") or {}).get("ProductListItems")) or []
            for it in items:
                code = str(it.get("Code") or "")
                if not code or code in seen:
                    continue
                price = money(it.get("Sp"))
                if price <= 0 or (cap and price > cap) or price < floor:
                    continue
                store = it.get("StoreNameWithState") or ""
                label = (it.get("ShippingLabel") or "").lower()
                local = _local(cfg, store)
                if "pickup" in label and not local:
                    continue
                seen.add(code)
                shipping = 0.0 if ("free" in label or "pickup" in label) else money(it.get("ShippingCost"))
                cond = str(it.get("Condition") or "")
                cond_txt = f"condition {cond}/5" if cond.isdigit() and cond != "0" else "condition not stated"
                rec = _base_record(
                    f"cc-{code}", it.get("Title") or "", price,
                    CASHCONVERTERS_SITE + (it.get("Url") or ""), shipping=shipping,
                    condition=f"Cash Converters - {cond_txt}",
                    image=it.get("AbsoluteImageUrl") or "", seller="Cash Converters",
                    location=f"Cash Converters {store}" + (" - local, can collect" if local else ""),
                    why=f"Cash Converters shop stock, {cond_txt}, tested in store, returns policy applies",
                    categories=it.get("ItemType") or "")
                brand = str(it.get("Brand") or "")
                if brand and brand.lower() not in ("macbook", "unbranded", "other"):
                    rec["specs"]["brand"] = brand
                out.append(rec)
            if len(items) < 24:
                break
            time.sleep(0.3)
    return out


# --------------------------------------------------------------------------- #
# Shopify stores: Reboxed, Hoxton Macs, UR, Stock Must Go - and any you add
# --------------------------------------------------------------------------- #
#
# Every Shopify shop publishes its catalogue as plain JSON at /products.json,
# 250 products a page - no key, no login, and not one of the paths its
# robots.txt asks crawlers to stay out of (the search pages are). So instead
# of searching the shop once per watch, the whole catalogue is read once,
# kept for shop_cache_hours, and every watch is matched against it here.
#
# That makes adding a shop a one-line job: any Shopify store can go in
# config.json under "shopify_stores" as {"name": ..., "domain": ...}.

SHOPIFY_STORES = {
    "reboxed": {
        "name": "Reboxed", "domain": "reboxed.co",
        "why": "Reboxed refurbished stock - warranty and returns terms are on the listing",
    },
    "hoxtonmacs": {
        "name": "Hoxton Macs", "domain": "www.hoxtonmacs.co.uk",
        "why": "Hoxton Macs refurbished stock - warranty and returns terms are on the listing",
    },
    "ur": {
        "name": "UR", "domain": "www.ur.co.uk",
        "why": "UR refurbished stock - warranty and returns terms are on the listing",
    },
    "stockmustgo": {
        "name": "Stock Must Go", "domain": "www.stockmustgo.co.uk",
        "why": "Stock Must Go refurbished stock - warranty and returns terms are on the listing",
    },
    # A pawn chain, not a refurbisher: about 12,000 one-off items, each tagged
    # with its grade and with whether the branch will post it. `pages` lets it
    # read past shopify_max_pages, which would stop at the first 2,000.
    "cashgenerator": {
        "name": "Cash Generator", "domain": "www.cashgenerator.co.uk",
        "why": "Cash Generator pawn-shop stock, checked in store - returns terms are on the listing",
        "pages": 60, "grade": "pre-owned", "tags": True,
    },
    # Sells new kit as well - most of 7,500 products. Only its "used" collection
    # is read (about 1,600), and only the product types that start "Used".
    "harrisoncameras": {
        "name": "Harrison Cameras", "domain": "www.harrisoncameras.co.uk",
        "why": "Harrison Cameras used stock, checked by the shop - warranty terms are on the listing",
        "collection": "used", "only_type": "used", "grade": "used", "pages": 16,
    },
}

# Shops on WooCommerce, read through its Store API (/wp-json/wc/store/v1) -
# public by design, no key. Same idea as the Shopify catalogue.
WOO_STORES = {
    "theioutlet": {
        "name": "The iOutlet", "domain": "www.theioutlet.com",
        "why": "The iOutlet refurbished stock, 12-month warranty - returns terms are on the listing",
    },
}

# Things a shop lists beside its stock that are not stock.
_NOT_STOCK_RE = re.compile(r"\b(repairs?|gift ?cards?|vouchers?|extended warranty|insurance)\b", re.I)

# domain -> (fetched at, records)
_CATALOGUES: dict[str, tuple[float, list[dict]]] = {}

# A product's options, by name. Colour is cosmetic and a grade is a grade -
# neither earns a row of its own; the cheapest in-stock one is what is shown.
# Anything else (capacity, size, RAM, connectivity) is a different thing to buy.
_COSMETIC_RE = re.compile(r"colou?r|finish|strap|band")
_GRADE_RE = re.compile(r"condition|grade|cosmetic|quality")
_GRADE_IN_TITLE_RE = re.compile(
    r"(?:-\s*|grade\s+)(pristine|premium|excellent|very good|great|good|fair)\s*$", re.I)


def _base_url(domain: str) -> str:
    return "https://" + domain.strip().strip("/").replace("https://", "").replace("http://", "")


def _slug(domain: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", domain.lower().replace("www.", ""))[:24]


def _cached_catalogue(domain: str, cfg: dict, fresh: bool):
    ttl = float(cfg.get("shop_cache_hours", 6) or 0) * 3600
    hit = _CATALOGUES.get(domain)
    if hit and ttl and not fresh and time.time() - hit[0] < ttl:
        return hit[1]
    return None


def _shopify_catalogue(name: str, domain: str, why: str, cfg: dict, *, fresh: bool = False,
                       max_pages: int | None = None, opts: dict | None = None) -> list[dict]:
    """One record per product that has something in stock: its cheapest
    in-stock variant. Cached for shop_cache_hours.

    `opts` is the built-in store's own entry, for the few that need more than
    a name and an address: `pages` (a longer catalogue than shopify_max_pages),
    `collection` (read one collection, not the whole shop), `only_type` (keep
    only product types starting with this), `grade` (what
    to call stock with no grade of its own) and `tags` (Cash Generator's
    grade and collection-only tags)."""
    opts = opts or {}
    cached = _cached_catalogue(domain, cfg, fresh)
    if cached is not None:
        return cached

    base = _base_url(domain)
    pages = max(1, int(max_pages or opts.get("pages") or cfg.get("shopify_max_pages", 8) or 8))
    only_type = str(opts.get("only_type") or "").lower()
    path = f"/collections/{opts['collection']}" if opts.get("collection") else ""
    no_grade = str(opts.get("grade") or "refurbished")
    slug = _slug(domain)
    out, seen = [], set()
    for page in range(1, pages + 1):
        payload = _get_json(f"{base}{path}/products.json?limit=250&page={page}", label=name,
                            headers={"Referer": base + "/"})
        products = payload.get("products") if isinstance(payload, dict) else None
        if products is None:
            raise SourceError(f"{name} did not return a Shopify catalogue - is "
                              f"{domain} a Shopify store?", fatal=True)
        for prod in products:
            pid = str(prod.get("id") or "")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            if only_type and not str(prod.get("product_type") or "").lower().startswith(only_type):
                continue
            tag_grade, collect_from = "", ""
            if opts.get("tags"):
                tags = prod.get("tags") or []
                for tag in (tags.split(",") if isinstance(tags, str) else tags):
                    tag = str(tag).strip()
                    low = tag.lower()
                    if low.startswith("fulfilment:collection only"):
                        collect_from = tag.split(" from ", 1)[-1]
                    elif low in ("new", "new other") or re.match(r"(pre-owned|refurbished): grade [a-f]$", low):
                        tag_grade = tag.replace(": ", ", ")
                if tag_grade.lower().endswith("grade f"):
                    continue            # the shop's own mark for faulty and spares-only
            # Which of the product's options are cosmetic (colour) or a grade,
            # and which make it a different thing to buy (128GB vs 512GB)?
            spec_pos, grade_pos = [], None
            for opt in prod.get("options") or []:
                oname = str(opt.get("name") or "").strip().lower()
                pos = opt.get("position")
                if pos not in (1, 2, 3) or oname == "title":
                    continue
                if _COSMETIC_RE.search(oname):
                    continue
                if _GRADE_RE.search(oname):
                    grade_pos = pos
                    continue
                spec_pos.append(pos)
            # One row per spec: the cheapest in-stock colour and grade of it.
            cheapest: dict[tuple, tuple[float, dict]] = {}
            for v in prod.get("variants") or []:
                if not v.get("available"):
                    continue
                price = money(v.get("price"))
                if price <= 0:
                    continue
                key = tuple(str(v.get(f"option{pos}") or "").strip() for pos in spec_pos)
                if key not in cheapest or price < cheapest[key][0]:
                    cheapest[key] = (price, v)
            if not cheapest:
                continue
            title = (prod.get("title") or "").strip()
            images = prod.get("images") or []
            image = (images[0].get("src") or "") if images else ""
            if image.startswith("//"):
                image = "https:" + image
            vendor = str(prod.get("vendor") or "").strip()
            for key, (price, variant) in cheapest.items():
                spec = " / ".join(k for k in key if k)
                grade = str(variant.get(f"option{grade_pos}") or "").strip() if grade_pos else ""
                if not grade:
                    m = _GRADE_IN_TITLE_RE.search(title)
                    grade = m.group(1) if m else tag_grade
                # a branch of the shop ("Cash Generator Leyland") is where it is, not who made it
                branch = vendor if vendor.lower().startswith(name.lower() + " ") else ""
                suffix = re.sub(r"[^a-z0-9]+", "", spec.lower())
                rec = _base_record(
                    f"shp-{slug}-{pid}" + (f"-{suffix}" if suffix else ""),
                    f"{title} - {spec}" if spec else title, price,
                    f"{base}/products/{prod.get('handle') or ''}?variant={variant.get('id') or ''}",
                    condition=f"{name} - {grade or no_grade}", image=image, seller=name,
                    location=(f"{branch} - collection only" if collect_from
                              else f"{branch or name} (UK delivery)"),
                    why=(f"{grade} - " if grade else "") + why,
                    categories=str(prod.get("product_type") or ""))
                if collect_from:
                    rec["collect_from"] = collect_from
                # a vendor that is just the shop's own name says nothing about the item
                if vendor and not branch and vendor.lower() not in (
                        name.lower(), domain.lower(), domain.lower().replace("www.", "")):
                    rec["specs"].setdefault("brand", vendor)
                out.append(rec)
        if len(products) < 250:
            break
        time.sleep(0.4)             # be polite
    else:
        if not max_pages:               # a Test reads one page on purpose
            log(f"  [{name}] catalogue is longer than {pages} pages - read the first "
                f"{pages * 250:,} products (raise shopify_max_pages in config.json for more)")
    _CATALOGUES[domain] = (time.time(), out)
    return out


def _woo_catalogue(name: str, domain: str, why: str, cfg: dict, *, fresh: bool = False,
                   max_pages: int | None = None) -> list[dict]:
    """A WooCommerce shop's in-stock products through its Store API, 100 a
    page. Shops like The iOutlet list every colour and grade of a model as a
    product of its own ("iPhone 13 128GB - Blue - Grade B"), so those parts
    come out of the title and the cheapest of each model is the row shown -
    the same result the Shopify reader gets from variants."""
    cached = _cached_catalogue(domain, cfg, fresh)
    if cached is not None:
        return cached

    base = _base_url(domain)
    pages = max(1, int(max_pages or cfg.get("woo_max_pages", 20) or 20))
    slug = _slug(domain)
    cheapest: dict[str, tuple[float, dict]] = {}
    for page in range(1, pages + 1):
        payload = _get_json(f"{base}/wp-json/wc/store/v1/products?per_page=100&page={page}"
                            "&stock_status=instock", label=name, headers={"Referer": base + "/"})
        if not isinstance(payload, list):
            raise SourceError(f"{name} did not return a WooCommerce catalogue - is "
                              f"{domain} a WooCommerce store?", fatal=True)
        for prod in payload:
            if not isinstance(prod, dict) or not prod.get("is_in_stock") \
                    or prod.get("is_purchasable") is False or prod.get("is_password_protected"):
                continue
            prices = prod.get("prices") or {}
            if str(prices.get("currency_code") or "GBP").upper() != "GBP":
                continue
            try:
                price = int(prices.get("price") or 0) / (10 ** int(prices.get("currency_minor_unit", 2)))
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            grade, colours = "", set()
            for attr in prod.get("attributes") or []:
                aname = str(attr.get("name") or "").lower()
                terms = [html.unescape(str(t.get("name") or "")).strip() for t in attr.get("terms") or []]
                if _GRADE_RE.search(aname) and len(terms) == 1:
                    grade = terms[0]
                elif _COSMETIC_RE.search(aname):
                    colours.update(t.lower() for t in terms)
            title = html.unescape(str(prod.get("name") or "")).replace("\u2013", "-").replace("\u2014", "-")
            kept = []
            for part in re.split(r"\s+-\s+", title):
                low = part.strip().lower()
                if low in colours:
                    continue
                if low.startswith("grade "):
                    grade = grade or part.strip()[6:]
                    continue
                kept.append(part.strip())
            model = " - ".join(k for k in kept if k)
            if not model or _NOT_STOCK_RE.search(model):
                continue
            images = prod.get("images") or []
            rec = _base_record(
                f"woo-{slug}-{zlib.crc32(model.lower().encode('utf-8')):08x}", model, price,
                str(prod.get("permalink") or base),
                condition=f"{name} - {('grade ' + grade) if grade else 'refurbished'}",
                image=(images[0].get("src") or "") if images else "", seller=name,
                location=f"{name} (UK delivery)",
                why=(f"grade {grade} - " if grade else "") + why,
                categories=", ".join(html.unescape(str(c.get("name") or ""))
                                     for c in (prod.get("categories") or [])[:3]))
            if model not in cheapest or price < cheapest[model][0]:
                cheapest[model] = (price, rec)
        if len(payload) < 100:
            break
        time.sleep(0.4)             # be polite
    else:
        if not max_pages:
            log(f"  [{name}] catalogue is longer than {pages} pages - read the first "
                f"{pages * 100:,} products (raise woo_max_pages in config.json for more)")
    out = [rec for _, rec in cheapest.values()]
    _CATALOGUES[domain] = (time.time(), out)
    return out


# domain -> "shopify" or "woo", once a store you added has answered as one.
_STORE_KIND: dict[str, str] = {}


def _any_catalogue(name: str, domain: str, why: str, cfg: dict, *, fresh: bool = False,
                   max_pages: int | None = None) -> list[dict]:
    """A store from "shopify_stores" in config.json: Shopify first, then
    WooCommerce, and whichever answered is remembered for next time."""
    kind = _STORE_KIND.get(domain)
    if kind != "woo":
        try:
            records = _shopify_catalogue(name, domain, why, cfg, fresh=fresh, max_pages=max_pages)
            _STORE_KIND[domain] = "shopify"
            return records
        except SourceError as exc:
            if kind == "shopify" or "Network problem" in str(exc):
                raise
    try:
        records = _woo_catalogue(name, domain, why, cfg, fresh=fresh, max_pages=max_pages)
    except SourceError as exc:
        if kind == "woo" or "Network problem" in str(exc):
            raise
        raise SourceError(f"{name} ({domain}) has no catalogue the app can read - it has to "
                          "be a Shopify or WooCommerce shop.", fatal=True) from exc
    _STORE_KIND[domain] = "woo"
    return records


def _shopify_match(records: list[dict], watch: dict, cfg: dict | None = None) -> list[dict]:
    """The catalogue rows this watch wants. Stock a branch will not post is
    dropped unless the branch is in one of your `local_towns`."""
    cap = watch.get("max_price")
    floor = watch.get("min_price") or 0
    out = []
    for r in records:
        if r["total"] < floor or (cap and r["total"] > cap):
            continue
        local = ""
        if r.get("collect_from"):
            local = _local(cfg or {}, r["collect_from"])
            if not local:
                continue
        if not is_relevant(r, watch):
            continue
        rec = dict(r, specs=dict(r.get("specs") or {}))
        if local:
            rec["location"] += " - local, can collect"
        out.append(rec)
    return out


def _fresh(cfg: dict) -> bool:
    return not float(cfg.get("shop_cache_hours", 6) or 0)


def _shopify_source(key: str):
    store = SHOPIFY_STORES[key]

    def search(watch: dict, cfg: dict) -> list[dict]:
        records = _shopify_catalogue(store["name"], store["domain"], store["why"], cfg,
                                     fresh=_fresh(cfg), opts=store)
        return _shopify_match(records, watch, cfg)
    search.__doc__ = f"{store['name']}'s Shopify catalogue, matched against the watch."
    return search


def _woo_source(key: str):
    store = WOO_STORES[key]

    def search(watch: dict, cfg: dict) -> list[dict]:
        records = _woo_catalogue(store["name"], store["domain"], store["why"], cfg, fresh=_fresh(cfg))
        return _shopify_match(records, watch, cfg)
    search.__doc__ = f"{store['name']}'s WooCommerce catalogue, matched against the watch."
    return search


def search_custom_stores(watch: dict, cfg: dict) -> list[dict]:
    """The stores listed under "shopify_stores" in config.json - Shopify or
    WooCommerce, despite the key's name, which is kept so existing config
    files carry on working. One that fails
    is logged and skipped - it does not take the others down with it."""
    out = []
    for store in cfg.get("shopify_stores") or []:
        if not isinstance(store, dict) or not store.get("domain") or store.get("enabled") is False:
            continue
        if any(str(store["domain"]).lower().replace("www.", "") == b["domain"].replace("www.", "")
               for b in (*SHOPIFY_STORES.values(), *WOO_STORES.values())):
            continue                    # already built in - don't list everything twice
        name = str(store.get("name") or store["domain"])
        try:
            records = _any_catalogue(
                name, str(store["domain"]), str(store.get("why") or f"{name} shop stock"), cfg,
                fresh=_fresh(cfg))
        except SourceError as exc:
            if store["domain"] not in _CUSTOM_WARNED:
                _CUSTOM_WARNED.add(store["domain"])
                log(f"  ! {name}: {exc}")
            continue
        out.extend(_shopify_match(records, watch, cfg))
    return out


_CUSTOM_WARNED: set[str] = set()


# --------------------------------------------------------------------------- #
# feeds: fetched once per scan, matched against every watch
# --------------------------------------------------------------------------- #

PRICE_RE = re.compile(r"£\s?(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)")


def _price_in(text: str) -> float:
    m = PRICE_RE.search(text or "")
    return money(m.group(1).replace(",", "")) if m else 0.0


# The third is HotUKDeals' Amazon Resale tag (still named for Amazon Warehouse
# in the address): returned and open-box Amazon stock that someone has posted.
# It is the only free way to Amazon's prices - see the README for the rest.
HUKD_FEEDS = ["https://www.hotukdeals.com/rss/new", "https://www.hotukdeals.com/rss/hot",
              "https://www.hotukdeals.com/rss/tag/amazon-warehouse"]


# Merchants a HotUKDeals post can name that do not sell from the UK: the
# other Amazons, and the marketplaces that ship from China.
NOT_UK_MERCHANT_RE = re.compile(
    r"\b(?:germany|deutschland|france|spain|italy|netherlands|poland|belgium|ireland|usa|"
    r"us|japan|china|aliexpress|temu|banggood|geekbuying|gearbest|shein|wish|tomtop|"
    r"dhgate|cafago|miravia|tiktok)\b|\.(?:de|fr|es|it|nl|pl|com\.be|ie|co\.jp)\b", re.I)


def fetch_hotukdeals(cfg: dict) -> list[dict]:
    """HotUKDeals' RSS. Each item's description opens with '<strong>£price -
    merchant</strong>' and a thumbnail, which is all that's needed. Extra
    feeds can be added as `hukd_tags` in config.json (e.g. "laptop")."""
    feeds = list(cfg.get("hukd_feeds") or HUKD_FEEDS)
    for tag in cfg.get("hukd_tags") or []:
        feeds.append(f"https://www.hotukdeals.com/rss/tag/{urllib.parse.quote(str(tag))}")
    seen, out = set(), []
    for url in feeds:
        xml = _get_text(url, label="HotUKDeals")
        try:
            root = ElementTree.fromstring(xml)
        except ElementTree.ParseError as exc:
            raise SourceError(f"HotUKDeals feed wasn't XML ({exc}) - it may be blocking "
                              "non-browser requests.", fatal=True) from exc
        for item in root.iter("item"):
            link = (item.findtext("link") or "").strip()
            title = html.unescape(item.findtext("title") or "").strip()
            # the feed puts the post's "temperature" in front: "154° - Dewalt..."
            title = re.sub(r"^-?\d+\s*°\s*-\s*", "", title)
            if not link or not title:
                continue
            m = re.search(r"-(\d+)/?$", link)
            did = m.group(1) if m else link
            if did in seen:
                continue
            seen.add(did)
            desc = html.unescape(item.findtext("description") or "")
            price = _price_in(desc)
            if price <= 0:
                continue                 # no price in the post - it can't be scored
            mm = re.search(r"<strong>[^<]*?-\s*([^<]+)</strong>", desc)
            merchant = mm.group(1).strip() if mm else ""
            img = re.search(r'<img[^>]+src="([^"]+)"', desc)
            rec = _base_record(
                f"hukd-{did}", title, price, link,
                condition="New - " + (merchant or "deal"), image=img.group(1) if img else "",
                seller=merchant or "HotUKDeals",
                location=f"HotUKDeals - {merchant}" if merchant else "HotUKDeals",
                why="a community-posted deal on a new item; the price is what the poster saw",
                categories=item.findtext("category") or "")
            if NOT_UK_MERCHANT_RE.search(merchant):
                # "Amazon Germany", "AliExpress": the title can look entirely
                # British, so the UK-only rule is told here. uk_ok() drops it.
                rec["country"] = "XX"
            out.append(rec)
        time.sleep(0.3)
    return out


REDDIT_HWS = "https://www.reddit.com/r/hardwareswapuk/new.json?limit=100&raw_json=1"
REDDIT_UA = f"deal-hunter/{__version__} (personal desktop app; read-only)"


def fetch_reddit_hws(cfg: dict) -> list[dict]:
    """r/hardwareswapuk through Reddit's public JSON. Posts look like
    '[UK-CDF] [H] ThinkPad T480 [W] PayPal' - the [H] part is what is for
    sale; the price is usually in the body. Posts with no price are skipped
    (they can't be scored). No buyer protection here - it's a person."""
    url = cfg.get("reddit_hws_url") or REDDIT_HWS
    payload = _get_json(url, headers={"User-Agent": REDDIT_UA, "Accept": "application/json"},
                        label="Reddit")
    children = (((payload or {}).get("data") or {}).get("children")) if isinstance(payload, dict) else None
    if children is None:
        raise SourceError("Reddit gave an unexpected reply - it may be blocking this client.",
                          fatal=True)
    out = []
    for child in children:
        d = child.get("data") or {}
        title = html.unescape(d.get("title") or "")
        if d.get("stickied") or "[h]" not in title.lower():
            continue
        flair = (d.get("link_flair_text") or "").lower()
        if any(w in flair for w in ("closed", "sold", "buying", "wanted")):
            continue
        have = re.search(r"\[h\](.*?)(\[w\]|$)", title, flags=re.I | re.S)
        have_txt = (have.group(1) if have else title).strip(" -:")
        if not have_txt or re.fullmatch(r"(paypal|cash|bank transfer|money|£|local cash)+[\s/,&+]*",
                                        have_txt, re.I):
            continue                     # they *have* money and *want* an item
        body = html.unescape(d.get("selftext") or "")
        price = _price_in(body) or _price_in(title)
        if price <= 0:
            continue
        loc = re.match(r"\[([A-Z]{2,3}-[A-Z0-9]+)\]", title)
        thumb = d.get("thumbnail") or ""
        if not thumb.startswith("http"):
            thumb = ""
        rec = _base_record(
            f"rhws-{d.get('id')}", have_txt, price,
            "https://www.reddit.com" + (d.get("permalink") or ""),
            condition="Used - private seller", image=thumb, seller=f"u/{d.get('author', '')}",
            location=f"r/hardwareswapuk {loc.group(1) if loc else ''}".strip(),
            why="a private sale on Reddit - no buyer protection; pay by PayPal Goods & Services only",
            trusted=False)
        rec["no_feedback"] = True
        out.append(rec)
    return out


def match_feed_to_watches(records: list[dict], watches: list[dict]) -> dict[str, list[dict]]:
    """Give each feed item to every enabled watch whose query it satisfies.

    A watch query like 'thinkpad t480 OR t490' matches when all the words of
    any one alternative appear in the title, whole-word. Global excludes and
    the watch's own spec/word filters are applied later by process_records.
    """
    per_watch: dict[str, list[dict]] = {}
    for watch in watches:
        alts = [a.split() for a in cex_queries(watch["query"])]
        hits = [dict(rec, specs=dict(rec.get("specs") or {}))
                for rec in records
                if any(title_has_all(rec["title"], words) for words in alts if words)]
        if hits:
            per_watch[watch["name"]] = hits
    return per_watch


# --------------------------------------------------------------------------- #
# registry
# --------------------------------------------------------------------------- #

# key -> (label, kind, function). kind: "shop" searches per watch; "feed" is
# fetched once per scan and matched. Order is the order on the Settings tab.
SOURCES = {
    "backmarket":     ("Back Market",      "shop", search_backmarket),
    "musicmagpie":    ("musicMagpie",      "shop", search_musicmagpie),
    "cashconverters": ("Cash Converters",  "shop", search_cashconverters),
    "reboxed":        ("Reboxed",          "shop", _shopify_source("reboxed")),
    "hoxtonmacs":     ("Hoxton Macs",      "shop", _shopify_source("hoxtonmacs")),
    "ur":             ("UR",               "shop", _shopify_source("ur")),
    "stockmustgo":    ("Stock Must Go",    "shop", _shopify_source("stockmustgo")),
    "theioutlet":     ("The iOutlet",      "shop", _woo_source("theioutlet")),
    "cashgenerator":  ("Cash Generator",   "shop", _shopify_source("cashgenerator")),
    "harrisoncameras": ("Harrison Cameras", "shop", _shopify_source("harrisoncameras")),
    "custom_stores":  ("Your stores",      "shop", search_custom_stores),
    "hukd":           ("HotUKDeals",       "feed", fetch_hotukdeals),
    "reddit_hws":     ("r/hardwareswapuk", "feed", fetch_reddit_hws),
}

FEED_SOURCE_LABELS = [label for label, kind, _ in SOURCES.values() if kind == "feed"]


def test_source(key: str, cfg: dict) -> tuple[bool, str]:
    """One live call, for the Settings tab's Test button. Bypasses the cache."""
    label, kind, fn = SOURCES[key]
    if key in SHOPIFY_STORES or key in WOO_STORES or key == "custom_stores":
        stores = ([SHOPIFY_STORES[key]] if key in SHOPIFY_STORES else
                  [WOO_STORES[key]] if key in WOO_STORES else
                  [s for s in (cfg.get("shopify_stores") or [])
                   if isinstance(s, dict) and s.get("domain") and s.get("enabled") is not False])
        if not stores:
            return False, ('No stores listed yet. Add them to config.json as "shopify_stores": '
                           '[{"name": "Shop name", "domain": "www.example.co.uk"}].')
        parts, ok = [], True
        for store in stores:
            name = str(store.get("name") or store["domain"])
            domain, why = str(store["domain"]), str(store.get("why") or "")
            # One page is enough to know it answers - and is not the catalogue,
            # so whatever was cached before the test goes back afterwards.
            kept = _CATALOGUES.get(domain)
            try:
                if key in SHOPIFY_STORES:
                    found = _shopify_catalogue(name, domain, why, cfg, fresh=True, max_pages=1, opts=store)
                elif key in WOO_STORES:
                    found = _woo_catalogue(name, domain, why, cfg, fresh=True, max_pages=1)
                else:
                    found = _any_catalogue(name, domain, why, cfg, fresh=True, max_pages=1)
                if kept:
                    _CATALOGUES[domain] = kept
                else:
                    _CATALOGUES.pop(domain, None)
            except SourceError as exc:
                ok = False
                parts.append(f"{name}: {exc}")
                continue
            if found:
                parts.append(f"{name}: {len(found)} in stock on the first page, e.g. "
                             f"{found[0]['title'][:40]} at £{found[0]['total']:.2f}")
            else:
                ok = False
                parts.append(f"{name}: answered, but nothing on the first page is in stock")
        return ok, ("Connected - " if ok else "") + " | ".join(parts)
    if kind == "shop":
        probe = {"name": "test", "query": "macbook", "max_price": 5000, "min_price": 0,
                 "result_limit": 5}
        found = fn(probe, dict(cfg, shop_cache_hours=0))
        if not found:
            return False, f"{label} answered, but the test search found nothing in stock."
        return True, (f"Connected - {len(found)} test results, e.g. "
                      f"{found[0]['title'][:50]} at £{found[0]['total']:.2f}")
    found = fn(cfg)
    if not found:
        return False, f"{label} answered, but nothing came back."
    return True, f"Connected - {len(found)} items in the feed, newest: {found[0]['title'][:50]}"
