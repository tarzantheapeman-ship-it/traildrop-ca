#!/usr/bin/env python3
"""
TrailDrop CA — Deal feed updater.

Refreshes data/deals.json from:
  1. Public Shopify collection/catalog JSON endpoints (e.g. Geartrade, SAIL, Durston Gear, Mount Trail, Adotec Gear)
  2. Server-rendered Next.js PLP catalog pages (Altitude Sports, The Last Hunt)
  3. Public Squarespace store JSON endpoints via ?format=json (e.g. Northern Ultralight)
  4. Public WooCommerce Store API v1 endpoints (e.g. Boreal Ventures)
  5. Server-rendered nopCommerce category pages (e.g. Adventure Gear Canada)
  6. Affiliate network CSV feeds (AvantLink CA, Impact, Rakuten, CJ) via --csv

Uses Python 3 standard library only (no third-party packages required).
Respects HTTP errors cleanly and never attempts to bypass anti-bot protections.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import html as htmllib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "scripts" / "sources.json"
DEFAULT_OUTPUT = ROOT / "data" / "deals.json"
USER_AGENT = "TrailDropCA/1.0 (+https://traildrop.ca; deal-aggregator)"

CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("Accessories & Lighting", ("wallet", "massage roller", "smartphone holder", "phone holder", "bellows", "bidet", "funnel", "bear locker", "bear bag", "stuff sack", "dry sack", "drybag", "compression bag", "boot lace", "battery charger", "lampshade", "binocular", "sharpener", "fire steel", "ferro rod", "grangers", "gear cleaner", "leather conditioner", "performance wash", "repel", "repair kit")),
    ("Tents & Shelters", ("tent", "tarp", "bivy", "bivvy", "footprint", "shelter", "hammock", "stake", "guyline")),
    ("Sleeping Pads", ("sleeping pad", "sleeping mat", "camping mat", "air mattress", "airbed", "camping cot", "camp cot", "folding cot", "foam mat", "sit mat", "litemat", "tensor", "neoair", "switchback", "zoom ul", "pillow")),
    ("Sleeping Bags & Quilts", ("sleeping bag", "quilt", "mummy bag", "bag liner", "revelation", "enigma", "disco", "solar eco", "solar ultra")),
    ("Backpacks", ("backpack", "daypack", "pack ", "rucksack", "fastpack", "waist pack", "hip pack", "talon", "atmos", "aether", "amber", "kyte", "miko", "sundown", "dreamline")),
    ("Camp Kitchen", ("stove", "pot", "kettle", "cook set", "cookware", "dutch oven", "spork", "cutlery", "bottle", "reservoir", "filter", "hydration", "mug", "cup")),
    ("Footwear", ("boot", "trail run", "hiking shoe", "trail shoe", "running shoe", "approach shoe", "hiker", "sandal", "gtx", "moab", "challenger", "timp", "norvan", "aequilibrium")),
    ("Apparel & Rain Gear", ("jacket", "hoody", "hoodie", "rain pant", "pant", "fleece", "merino", "base layer", "tee", "shirt", "vest", "parka", "anorak", "toque", "beanie", "glove", "mitten")),
]


def classify_category(text: str) -> str:
    low = text.lower()
    for category, keywords in CATEGORY_RULES:
        if any(kw in low for kw in keywords):
            return category
    return "Accessories & Lighting"


def extract_capacity(title: str) -> str | None:
    m = re.search(r"\b([1-4])\s*(?:p|person|-person)\b", title, re.I)
    return f"{m.group(1)}P" if m else None


def extract_volume(title: str) -> int | None:
    m = re.search(r"\b(\d{1,3})\s*(?:\+\s*\d+\s*)?-?\s*l\b", title, re.I)
    if not m:
        return None
    val = int(m.group(1))
    return val if 5 <= val <= 130 else None


def extract_temp_c(title: str) -> int | None:
    m = re.search(r"(-?\d{1,2})\s*°?\s*c\b", title, re.I)
    return int(m.group(1)) if m else None


def extract_gender(text: str) -> str:
    low = text.lower()
    if "women" in low or "wmns" in low or "femme" in low:
        return "Women's"
    if "men's" in low or "mens" in low or " men" in low or "homme" in low:
        return "Men's"
    if "youth" in low or "kid" in low or "junior" in low:
        return "Youth"
    return "Unisex"


def is_ultralight(text: str) -> bool:
    low = text.lower()
    return any(tok in low for tok in ("ultralight", " ul ", " ul", "carbon", "lite", "hyper", "dyneema"))


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:64]


def apply_affiliate(url: str, retailer: str, templates: dict[str, str], extra_params: dict[str, str] | None = None) -> str:
    if extra_params:
        parsed = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qs(parsed.query)
        for k, v in extra_params.items():
            q[k] = [v]
        url = urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(q, doseq=True)))
    tpl = (templates or {}).get(retailer, "").strip()
    if tpl and "{url}" in tpl:
        return tpl.replace("{url}", urllib.parse.quote(url, safe=""))
    return url


def fetch_json(url: str, timeout: int = 15) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def fetch_shopify_source(src: dict[str, Any], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    deals: list[dict[str, Any]] = []
    retailer = src["retailer"]
    base = src["baseUrl"].rstrip("/")
    collection = (src.get("collection") or "all").strip()
    max_pages = int(src.get("maxPages", 3))
    min_disc = int(cfg.get("minDiscountPct", 10))
    currency = (src.get("currency") or "CAD").upper()
    fx_rates = cfg.get("fxRates") or {"CAD": 1.0, "USD": 1.40}
    fx_mult = float(fx_rates.get(currency, 1.0))
    ca_brands = {b.lower() for b in cfg.get("canadianBrands", [])}
    templates = cfg.get("affiliateTemplates", {})

    for page in range(1, max_pages + 1):
        if collection == "all":
            endpoint = f"{base}/products.json?limit=250&page={page}"
        else:
            endpoint = f"{base}/collections/{collection}/products.json?limit=250&page={page}"
        try:
            payload = fetch_json(endpoint)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            print(f"[warn] {retailer} ({collection}) page {page}: {exc}", file=sys.stderr)
            break

        products = payload.get("products") or []
        if not products:
            break

        for prod in products:
            variants = prod.get("variants") or []
            best_var = None
            best_disc = 0
            any_stock = False
            for var in variants:
                if var.get("available"):
                    any_stock = True
                try:
                    sale = float(var.get("price") or 0) * fx_mult
                    reg = float(var.get("compare_at_price") or 0) * fx_mult
                except ValueError:
                    continue
                if reg > sale > 0:
                    disc = round((1 - sale / reg) * 100)
                    if disc >= min_disc and (best_var is None or disc > best_disc or (disc == best_disc and var.get("available"))):
                        best_var = (sale, reg, disc)
                        best_disc = disc

            if not best_var:
                continue

            sale, reg, disc = best_var
            brand = (prod.get("vendor") or retailer).strip()
            raw_title = (prod.get("title") or "").strip()
            title = re.sub(rf"^{re.escape(brand)}\s*[-–:]\s*", "", raw_title, flags=re.I)
            tags = " ".join(prod.get("tags") or [])
            blob = f"{brand} {title} {prod.get('product_type', '')} {tags}"
            handle = prod.get("handle") or ""
            fallback_url = base if collection == "all" else f"{base}/collections/{collection}"
            product_url = f"{base}/products/{urllib.parse.quote(handle)}" if handle else fallback_url
            images = prod.get("images") or []
            image_url = (images[0].get("src") or "").strip() if images else None
            temp_c = extract_temp_c(title)

            deals.append({
                "id": slugify(f"{retailer}-{brand}-{title}"),
                "brand": brand,
                "title": title,
                "category": classify_category(blob),
                "retailer": retailer,
                "salePrice": round(sale, 2),
                "regularPrice": round(reg, 2),
                "discountPct": disc,
                "dealType": "Past Season" if "discontinued" in blob.lower() or "past season" in blob.lower() else src.get("dealType", "Sale"),
                "inStock": any_stock,
                "finalSale": bool(src.get("finalSale", False)),
                "canadianBrand": brand.lower() in ca_brands,
                "ultralight": is_ultralight(blob),
                "gender": extract_gender(blob),
                "capacity": extract_capacity(title),
                "volumeL": extract_volume(title),
                "tempC": temp_c,
                "season": "All-Season" if "all-season" in blob.lower() else ("Winter" if (temp_c if temp_c is not None else 99) <= -10 else None),
                "rating": None,
                "color": None,
                "compareGroup": None,
                "imageUrl": image_url or None,
                "url": apply_affiliate(product_url, retailer, templates, src.get("affiliateParams")),
            })

    print(f"[ok] {retailer} ({collection}): fetched {len(deals)} discounted items")
    return deals


def fetch_plp_source(src: dict[str, Any], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Parse server-rendered Next.js PLP product cards (<article data-testid="plp-product-card">)
    used by Altitude Sports and The Last Hunt. Only includes items carrying a discount badge
    and two distinct CAD prices (regularPrice > salePrice).
    """
    deals: list[dict[str, Any]] = []
    retailer = src["retailer"]
    base = src["baseUrl"].rstrip("/")
    path = src["path"]
    max_pages = int(src.get("maxPages", 3))
    min_disc = int(cfg.get("minDiscountPct", 10))
    exclude_kw = [k.lower() for k in (src.get("excludeKeywords") or [])]
    ca_brands = {b.lower() for b in cfg.get("canadianBrands", [])}
    templates = cfg.get("affiliateTemplates", {})
    seen_hrefs: set[str] = set()

    for page in range(1, max_pages + 1):
        sep = "&" if "?" in path else "?"
        endpoint = f"{base}{path}" if page == 1 else f"{base}{path}{sep}page={page}"
        try:
            raw_html = fetch_text(endpoint)
        except (urllib.error.URLError, TimeoutError) as exc:
            print(f"[warn] {retailer} ({path}) page {page}: {exc}", file=sys.stderr)
            break

        clean = re.sub(r"<(style|script|svg)\b[^>]*>.*?</\1>", "", raw_html, flags=re.S | re.I)
        articles = re.findall(r'<article\b[^>]*data-testid="plp-product-card"[^>]*>.*?</article>', clean, flags=re.S)
        if not articles:
            break

        new_on_page = 0
        for art in articles:
            href_m = re.search(r'href="(/p/[^"]+)"', art)
            if not href_m:
                continue
            href = href_m.group(1)
            if href in seen_hrefs or any(tok in href for tok in ("giftcard", "gift-card", "magazine")):
                continue
            seen_hrefs.add(href)
            new_on_page += 1

            # Require an explicit negative percent discount badge on the card
            if not re.search(r"-\d{1,2}%", art):
                continue

            brand_m = re.search(r'data-testid="product-brand"[^>]*>([^<]+)<', art)
            alt_m = re.search(r'alt="([^"]+)"', art)
            if not brand_m or not alt_m:
                continue
            brand = htmllib.unescape(brand_m.group(1)).strip()
            title = re.sub(r"^Product image for\s+", "", htmllib.unescape(alt_m.group(1)).strip(), flags=re.I)
            title = re.sub(rf"^{re.escape(brand)}\s*[-–:]\s*", "", title, flags=re.I).strip()
            if not title:
                continue

            plain = htmllib.unescape(re.sub(r"<[^>]+>", " ", art))
            price_pairs = re.findall(r"C\$\s*([\d,]+)\s*\.\s*(\d{2})", plain)
            prices = [float(f"{whole.replace(',', '')}.{cents}") for whole, cents in price_pairs]
            if len(prices) < 2:
                continue
            sale = min(prices)
            reg = max(prices)
            if not (reg > sale > 0):
                continue
            disc = round((1 - sale / reg) * 100)
            if disc < min_disc:
                continue

            blob = f"{brand} {title}"
            if exclude_kw and any(kw in blob.lower() for kw in exclude_kw):
                continue

            src_m = re.search(r'src="(https://img\.[^"]+)"', art)
            image_url = None
            if src_m:
                image_url = htmllib.unescape(src_m.group(1)).strip()
                image_url = re.sub(r"([?&])w=\d+", r"\1w=640", image_url)

            product_url = f"{base}{urllib.parse.quote(href, safe='/')}"
            temp_c = extract_temp_c(title)
            deals.append({
                "id": slugify(f"{retailer}-{brand}-{title}"),
                "brand": brand,
                "title": title,
                "category": classify_category(blob),
                "retailer": retailer,
                "salePrice": round(sale, 2),
                "regularPrice": round(reg, 2),
                "discountPct": disc,
                "dealType": src.get("dealType", "Sale"),
                "inStock": True,
                "finalSale": bool(src.get("finalSale", False)),
                "canadianBrand": brand.lower() in ca_brands,
                "ultralight": is_ultralight(blob),
                "gender": extract_gender(blob),
                "capacity": extract_capacity(title),
                "volumeL": extract_volume(title),
                "tempC": temp_c,
                "season": "All-Season" if "all-season" in blob.lower() else ("Winter" if (temp_c if temp_c is not None else 99) <= -10 else None),
                "rating": None,
                "color": None,
                "compareGroup": None,
                "imageUrl": image_url,
                "url": apply_affiliate(product_url, retailer, templates, src.get("affiliateParams")),
            })

        if new_on_page == 0:
            break

    print(f"[ok] {retailer} ({path}): fetched {len(deals)} discounted items")
    return deals


def fetch_squarespace_source(src: dict[str, Any], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Parse public Squarespace store JSON endpoints (e.g. /store?format=json).
    Requires variant-level onSale=True because Squarespace retains stale salePriceMoney
    values from previous promotions on regular-priced items.
    """
    deals: list[dict[str, Any]] = []
    retailer = src["retailer"]
    base = src["baseUrl"].rstrip("/")
    path = src.get("path") or "/store"
    min_disc = int(cfg.get("minDiscountPct", 10))
    currency = (src.get("currency") or "CAD").upper()
    fx_rates = cfg.get("fxRates") or {"CAD": 1.0, "USD": 1.40}
    fx_mult = float(fx_rates.get(currency, 1.0))
    exclude_kw = [k.lower() for k in (src.get("excludeKeywords") or [])]
    ca_brands = {b.lower() for b in cfg.get("canadianBrands", [])}
    templates = cfg.get("affiliateTemplates", {})

    sep = "&" if "?" in path else "?"
    endpoint = f"{base}{path}{sep}format=json"
    try:
        payload = fetch_json(endpoint, timeout=20)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"[warn] {retailer} ({path}): {exc}", file=sys.stderr)
        return deals

    def parse_money(var: dict[str, Any], money_key: str, cents_key: str) -> float:
        money = var.get(money_key)
        if isinstance(money, dict) and money.get("value") not in (None, ""):
            return float(money["value"])
        raw = var.get(cents_key)
        if raw not in (None, ""):
            return float(raw) / 100.0
        return 0.0

    for item in payload.get("items") or []:
        raw_title = htmllib.unescape(item.get("title") or "")
        title = re.sub(r"\s+", " ", raw_title).strip()
        if not title:
            continue
        cats = " ".join(item.get("categories") or [])
        tags = " ".join(item.get("tags") or [])
        brand = (src.get("brand") or retailer).strip()
        blob = f"{brand} {title} {cats} {tags}"
        if exclude_kw and any(kw in blob.lower() for kw in exclude_kw):
            continue

        variants = item.get("variants") or []
        best_var = None
        best_disc = 0
        any_sale_stock = False
        for var in variants:
            if var.get("onSale") is not True:
                continue
            in_stock = bool(var.get("unlimited")) or int(var.get("qtyInStock") or 0) > 0
            if in_stock:
                any_sale_stock = True
            try:
                reg = parse_money(var, "priceMoney", "price") * fx_mult
                sale = parse_money(var, "salePriceMoney", "salePrice") * fx_mult
            except (ValueError, TypeError):
                continue
            if reg > sale > 0:
                disc = round((1 - sale / reg) * 100)
                if disc >= min_disc and (best_var is None or disc > best_disc or (disc == best_disc and in_stock)):
                    best_var = (sale, reg, disc)
                    best_disc = disc

        if not best_var:
            continue

        sale, reg, disc = best_var
        image_url = None
        for sub in item.get("items") or []:
            cand = (sub.get("assetUrl") or "").strip()
            if "images.squarespace-cdn.com" in cand:
                image_url = cand
                break
        if not image_url:
            top_img = (item.get("assetUrl") or "").strip()
            if "images.squarespace-cdn.com" in top_img:
                image_url = top_img
        if image_url and "?" not in image_url:
            image_url = f"{image_url}?format=750w"

        full_url = (item.get("fullUrl") or path).strip()
        product_url = full_url if full_url.startswith("http") else f"{base}{full_url}"
        temp_c = extract_temp_c(title)

        deals.append({
            "id": slugify(f"{retailer}-{brand}-{title}"),
            "brand": brand,
            "title": title,
            "category": classify_category(blob),
            "retailer": retailer,
            "salePrice": round(sale, 2),
            "regularPrice": round(reg, 2),
            "discountPct": disc,
            "dealType": "Past Season" if "discontinued" in blob.lower() or "past season" in blob.lower() else src.get("dealType", "Sale"),
            "inStock": any_sale_stock,
            "finalSale": bool(src.get("finalSale", False)),
            "canadianBrand": brand.lower() in ca_brands,
            "ultralight": is_ultralight(blob),
            "gender": extract_gender(blob),
            "capacity": extract_capacity(title),
            "volumeL": extract_volume(title),
            "tempC": temp_c,
            "season": "All-Season" if "all-season" in blob.lower() else ("Winter" if (temp_c if temp_c is not None else 99) <= -10 else None),
            "rating": None,
            "color": None,
            "compareGroup": None,
            "imageUrl": image_url,
            "url": apply_affiliate(product_url, retailer, templates, src.get("affiliateParams")),
        })

    print(f"[ok] {retailer} ({path}): fetched {len(deals)} discounted items")
    return deals


def fetch_woocommerce_source(src: dict[str, Any], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Parse public WooCommerce Store API v1 endpoints (/wp-json/wc/store/v1/products?on_sale=true).
    """
    deals: list[dict[str, Any]] = []
    retailer = src["retailer"]
    base = src["baseUrl"].rstrip("/")
    max_pages = int(src.get("maxPages", 4))
    min_disc = int(cfg.get("minDiscountPct", 10))
    currency = (src.get("currency") or "CAD").upper()
    fx_rates = cfg.get("fxRates") or {"CAD": 1.0, "USD": 1.40}
    fx_mult = float(fx_rates.get(currency, 1.0))
    exclude_kw = [k.lower() for k in (src.get("excludeKeywords") or [])]
    known_brands = sorted(src.get("knownBrands") or [], key=len, reverse=True)
    ca_brands = {b.lower() for b in cfg.get("canadianBrands", [])}
    templates = cfg.get("affiliateTemplates", {})

    for page in range(1, max_pages + 1):
        endpoint = f"{base}/wp-json/wc/store/v1/products?on_sale=true&per_page=100&page={page}"
        req = urllib.request.Request(endpoint, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                total_pages = int(resp.headers.get("X-WP-TotalPages") or resp.headers.get("x-wp-totalpages") or page)
                items = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            print(f"[warn] {retailer} (wc) page {page}: {exc}", file=sys.stderr)
            break

        if not isinstance(items, list) or not items:
            break

        for item in items:
            if item.get("on_sale") is not True:
                continue
            prices = item.get("prices") or {}
            try:
                minor = int(prices.get("currency_minor_unit", 2))
                div = float(10 ** minor)
                sale = float(prices.get("sale_price") or prices.get("price") or 0) / div * fx_mult
                reg = float(prices.get("regular_price") or 0) / div * fx_mult
            except (ValueError, TypeError):
                continue
            if not (reg > sale > 0):
                continue
            disc = round((1 - sale / reg) * 100)
            if disc < min_disc:
                continue

            raw_name = htmllib.unescape(item.get("name") or "")
            raw_name = re.sub(r"\s+", " ", raw_name).strip()
            if not raw_name:
                continue
            cats = [htmllib.unescape(c.get("name") or "") for c in (item.get("categories") or [])]
            tags = [htmllib.unescape(t.get("name") or "") for t in (item.get("tags") or [])]
            check_blob = f"{raw_name} {' '.join(cats)} {' '.join(tags)}".lower()
            if exclude_kw and any(kw in check_blob for kw in exclude_kw):
                continue

            is_clearance = "clearance" in check_blob
            title = re.sub(r",?\s*\(?(?:CLEARANCE|SPECIAL!?|NEW!?)\)?\s*$", "", raw_name, flags=re.I).strip()
            title = re.sub(r"\s+", " ", title).strip(" ,-") or raw_name

            brand = ""
            wc_brands = item.get("brands") or []
            if wc_brands and wc_brands[0].get("name"):
                brand = htmllib.unescape(wc_brands[0]["name"]).strip()
            if not brand:
                low_title = title.lower()
                low_cats = [c.lower() for c in cats]
                for kb in known_brands:
                    kbl = kb.lower()
                    if low_title.startswith(kbl) or any(kbl in lc for lc in low_cats):
                        brand = kb
                        break
            if not brand:
                brand = retailer

            if brand.lower() in ("mora",):
                brand = "Morakniv"
            elif brand.lower() == "condor tool and knife":
                brand = "Condor"

            images = item.get("images") or []
            image_url = ((images[0].get("src") or images[0].get("thumbnail") or "").strip()) if images else None
            permalink = (item.get("permalink") or base).strip()
            blob = f"{brand} {title} {' '.join(cats)}"
            temp_c = extract_temp_c(title)

            deals.append({
                "id": slugify(f"{retailer}-{brand}-{title}"),
                "brand": brand,
                "title": title,
                "category": classify_category(blob),
                "retailer": retailer,
                "salePrice": round(sale, 2),
                "regularPrice": round(reg, 2),
                "discountPct": disc,
                "dealType": "Clearance" if is_clearance else src.get("dealType", "Sale"),
                "inStock": bool(item.get("is_in_stock", True)),
                "finalSale": bool(src.get("finalSale", False)),
                "canadianBrand": brand.lower() in ca_brands,
                "ultralight": is_ultralight(blob),
                "gender": extract_gender(blob),
                "capacity": extract_capacity(title),
                "volumeL": extract_volume(title),
                "tempC": temp_c,
                "season": "All-Season" if "all-season" in blob.lower() else ("Winter" if (temp_c if temp_c is not None else 99) <= -10 else None),
                "rating": None,
                "color": None,
                "compareGroup": None,
                "imageUrl": image_url or None,
                "url": apply_affiliate(permalink, retailer, templates, src.get("affiliateParams")),
            })

        if page >= total_pages:
            break

    print(f"[ok] {retailer} (wc): fetched {len(deals)} discounted items")
    return deals


def fetch_nopcommerce_source(src: dict[str, Any], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Parse server-rendered nopCommerce category pages (.item-box cards with both
    .old-price and .actual-price). Used for Adventure Gear Canada.
    """
    deals: list[dict[str, Any]] = []
    retailer = src["retailer"]
    base = src["baseUrl"].rstrip("/")
    path = src["path"]
    max_pages = int(src.get("maxPages", 4))
    min_disc = int(cfg.get("minDiscountPct", 10))
    currency = (src.get("currency") or "CAD").upper()
    fx_rates = cfg.get("fxRates") or {"CAD": 1.0, "USD": 1.40}
    fx_mult = float(fx_rates.get(currency, 1.0))
    exclude_kw = [k.lower() for k in (src.get("excludeKeywords") or [])]
    ca_brands = {b.lower() for b in cfg.get("canadianBrands", [])}
    templates = cfg.get("affiliateTemplates", {})
    seen_hrefs: set[str] = set()

    def parse_price(raw_html: str) -> float:
        txt = htmllib.unescape(re.sub(r"<[^>]+>", "", raw_html))
        m = re.search(r"([\d,]+\.\d{2})", txt)
        return float(m.group(1).replace(",", "")) if m else 0.0

    for page in range(1, max_pages + 1):
        sep = "&" if "?" in path else "?"
        endpoint = f"{base}{path}" if page == 1 else f"{base}{path}{sep}pagenumber={page}"
        try:
            raw_html = fetch_text(endpoint, timeout=20)
        except (urllib.error.URLError, TimeoutError) as exc:
            print(f"[warn] {retailer} ({path}) page {page}: {exc}", file=sys.stderr)
            break

        page_nums = [int(x) for x in re.findall(r'data-page="(\d+)"', raw_html)]
        last_page = max(page_nums) if page_nums else 1
        boxes = re.split(r'<div[^>]+class="[^"]*item-box[^"]*"[^>]*>', raw_html)[1:]
        if not boxes:
            break

        for box in boxes:
            cut = re.search(r'class="[^"]*(?:pager|footer)[^"]*"', box)
            if cut:
                box = box[:cut.start()]
            old_m = re.search(r'class="[^"]*old-price[^"]*"[^>]*>(.*?)</span>', box, re.S)
            act_m = re.search(r'class="[^"]*actual-price[^"]*"[^>]*>(.*?)</span>', box, re.S)
            if not old_m or not act_m:
                continue
            reg = parse_price(old_m.group(1)) * fx_mult
            sale = parse_price(act_m.group(1)) * fx_mult
            if not (reg > sale > 0):
                continue
            disc = round((1 - sale / reg) * 100)
            if disc < min_disc:
                continue

            t_m = re.search(r'<h2[^>]*class="[^"]*product-title[^"]*"[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', box, re.S)
            if not t_m:
                continue
            href = t_m.group(1).strip()
            if href in seen_hrefs:
                continue
            seen_hrefs.add(href)

            raw_title = htmllib.unescape(re.sub(r"<[^>]+>", "", t_m.group(2)))
            raw_title = re.sub(r"\s+", " ", raw_title).strip()
            if not raw_title:
                continue

            is_clearance = bool(re.match(r"^(?:clearance|close\s*out|blowout)\b", raw_title, re.I))
            is_past = bool(re.match(r"^(?:discontinued|prior\s*season)\b", raw_title, re.I))
            cleaned = re.sub(
                r"^(?:clearance|close\s*out|blowout|discontinued|prior\s*season|sale)\s*(?:[:\-–|]\s*|\s+)",
                "",
                raw_title,
                flags=re.I,
            ).strip()

            brand = retailer
            title = cleaned
            pipe_m = re.search(r"\s*\|\s*([^|]+)$", cleaned)
            by_m = re.search(r"\s+by\s+([A-Z0-9][^|]{1,40})$", cleaned)
            if pipe_m and len(pipe_m.group(1).strip()) <= 35:
                brand = re.sub(r"[®™]", "", pipe_m.group(1)).strip()
                title = cleaned[:pipe_m.start()].strip()
            elif by_m:
                brand = re.sub(r"[®™]", "", by_m.group(1)).strip()
                title = cleaned[:by_m.start()].strip()

            blob = f"{brand} {title} {path.replace('/', ' ').replace('-', ' ')}"
            if exclude_kw and any(kw in blob.lower() for kw in exclude_kw):
                continue

            img_m = re.search(r'data-lazyloadsrc="([^"]+)"', box)
            image_url = htmllib.unescape(img_m.group(1)).strip() if img_m else None
            if not image_url:
                src_m = re.search(r'<img[^>]+src="(https?://[^"]+)"', box)
                image_url = htmllib.unescape(src_m.group(1)).strip() if src_m else None

            box_low = box.lower()
            in_stock = not any(tok in box_low for tok in ("out of stock", "out-of-stock", "sold out"))
            product_url = href if href.startswith("http") else f"{base}{href}"
            temp_c = extract_temp_c(title)

            deals.append({
                "id": slugify(f"{retailer}-{brand}-{title}"),
                "brand": brand,
                "title": title,
                "category": classify_category(blob),
                "retailer": retailer,
                "salePrice": round(sale, 2),
                "regularPrice": round(reg, 2),
                "discountPct": disc,
                "dealType": "Clearance" if is_clearance else ("Past Season" if is_past else src.get("dealType", "Sale")),
                "inStock": in_stock,
                "finalSale": bool(src.get("finalSale", False)),
                "canadianBrand": brand.lower() in ca_brands,
                "ultralight": is_ultralight(blob),
                "gender": extract_gender(blob),
                "capacity": extract_capacity(title),
                "volumeL": extract_volume(title),
                "tempC": temp_c,
                "season": "All-Season" if "all-season" in blob.lower() else ("Winter" if (temp_c if temp_c is not None else 99) <= -10 else None),
                "rating": None,
                "color": None,
                "compareGroup": None,
                "imageUrl": image_url or None,
                "url": apply_affiliate(product_url, retailer, templates, src.get("affiliateParams")),
            })

        if page >= last_page:
            break

    print(f"[ok] {retailer} ({path}): fetched {len(deals)} discounted items")
    return deals


def import_affiliate_csv(csv_path: Path, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Imports rows from standard affiliate CSV exports.
    Expected column aliases (case-insensitive):
      title/product_name/name, brand/manufacturer, retailer/merchant,
      sale_price/price, retail_price/regular_price/msrp, url/buy_url/link,
      category, in_stock
    """
    deals: list[dict[str, Any]] = []
    min_disc = int(cfg.get("minDiscountPct", 10))
    ca_brands = {b.lower() for b in cfg.get("canadianBrands", [])}
    templates = cfg.get("affiliateTemplates", {})

    def pick(row: dict[str, str], *keys: str) -> str:
        lower_map = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        for key in keys:
            if key in lower_map and lower_map[key]:
                return lower_map[key]
        return ""

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            title = pick(row, "title", "product_name", "name")
            if not title:
                continue
            brand = pick(row, "brand", "manufacturer") or "Unknown"
            retailer = pick(row, "retailer", "merchant", "store") or csv_path.stem
            url = pick(row, "buy_url", "url", "link", "product_url")
            try:
                sale = float(re.sub(r"[^0-9.]", "", pick(row, "sale_price", "price")))
                reg = float(re.sub(r"[^0-9.]", "", pick(row, "retail_price", "regular_price", "msrp", "compare_at_price")))
            except ValueError:
                continue
            if not (reg > sale > 0):
                continue
            disc = round((1 - sale / reg) * 100)
            if disc < min_disc:
                continue
            raw_cat = pick(row, "category", "department")
            stock_val = pick(row, "in_stock", "availability").lower()
            in_stock = stock_val not in ("false", "0", "no", "out of stock", "sold out")
            blob = f"{brand} {title} {raw_cat}"

            deals.append({
                "id": slugify(f"{retailer}-{brand}-{title}"),
                "brand": brand,
                "title": title,
                "category": raw_cat if raw_cat in dict(CATEGORY_RULES) else classify_category(blob),
                "retailer": retailer,
                "salePrice": round(sale, 2),
                "regularPrice": round(reg, 2),
                "discountPct": disc,
                "dealType": "Sale",
                "inStock": in_stock,
                "finalSale": retailer.lower() == "the last hunt",
                "canadianBrand": brand.lower() in ca_brands,
                "ultralight": is_ultralight(blob),
                "gender": extract_gender(blob),
                "capacity": extract_capacity(title),
                "volumeL": extract_volume(title),
                "tempC": extract_temp_c(title),
                "season": None,
                "rating": None,
                "color": None,
                "compareGroup": None,
                "imageUrl": pick(row, "image_url", "image", "img", "thumbnail", "picture_url") or None,
                "url": apply_affiliate(url, retailer, templates),
            })

    print(f"[ok] CSV {csv_path.name}: imported {len(deals)} discounted items")
    return deals


def assign_compare_groups(deals: list[dict[str, Any]]) -> None:
    """Group matching brand + normalized model titles listed at 2+ retailers."""
    stop = {"the", "and", "for", "with", "mens", "womens", "unisex", "adults", "discontinued", "past", "season", "tent", "backpack", "sleeping", "bag", "pad", "mat", "mattress", "pack"}
    buckets: dict[str, set[str]] = {}
    keys: dict[str, str] = {}

    for d in deals:
        tokens = [t for t in re.findall(r"[a-z0-9]+", d["title"].lower()) if t not in stop and len(t) > 1]
        if len(tokens) < 2:
            continue
        key = slugify(f"{d['brand']}-{'-'.join(tokens[:4])}")
        keys[d["id"]] = key
        buckets.setdefault(key, set()).add(d["retailer"])

    for d in deals:
        key = keys.get(d["id"])
        if key and len(buckets.get(key, set())) >= 2:
            d["compareGroup"] = key


def main() -> int:
    parser = argparse.ArgumentParser(description="Update TrailDrop CA deals.json")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--csv", type=Path, action="append", default=[], help="Affiliate CSV feed(s) to merge")
    parser.add_argument("--keep-existing", action="store_true", help="Keep existing deals when merging new feeds")
    parser.add_argument("--skip-shopify", action="store_true", help="Skip live Shopify JSON requests")
    parser.add_argument("--skip-plp", action="store_true", help="Skip live Next.js PLP catalog requests")
    parser.add_argument("--skip-squarespace", action="store_true", help="Skip live Squarespace store JSON requests")
    parser.add_argument("--skip-woocommerce", action="store_true", help="Skip live WooCommerce Store API requests")
    parser.add_argument("--skip-nopcommerce", action="store_true", help="Skip live nopCommerce catalog requests")
    args = parser.parse_args()

    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    existing = json.loads(args.output.read_text(encoding="utf-8")) if args.output.exists() else {"retailers": {}, "deals": []}

    by_id: dict[str, dict[str, Any]] = {}
    if args.keep_existing:
        for d in existing.get("deals", []):
            by_id[d["id"]] = d

    def merge_deal(d: dict[str, Any]) -> None:
        prev = by_id.get(d["id"])
        if prev and not d.get("imageUrl") and prev.get("imageUrl"):
            d["imageUrl"] = prev["imageUrl"]
        by_id[d["id"]] = d

    if not args.skip_shopify:
        for src in cfg.get("shopifyCollections", []):
            for d in fetch_shopify_source(src, cfg):
                merge_deal(d)

    if not args.skip_plp:
        for src in cfg.get("plpCatalogSources", []):
            for d in fetch_plp_source(src, cfg):
                merge_deal(d)

    if not args.skip_squarespace:
        for src in cfg.get("squarespaceSources", []):
            for d in fetch_squarespace_source(src, cfg):
                merge_deal(d)

    if not args.skip_woocommerce:
        for src in cfg.get("woocommerceSources", []):
            for d in fetch_woocommerce_source(src, cfg):
                merge_deal(d)

    if not args.skip_nopcommerce:
        for src in cfg.get("nopcommerceSources", []):
            for d in fetch_nopcommerce_source(src, cfg):
                merge_deal(d)

    for csv_path in args.csv:
        for d in import_affiliate_csv(csv_path, cfg):
            merge_deal(d)

    deals = sorted(by_id.values(), key=lambda d: (-d["discountPct"], d["salePrice"]))
    assign_compare_groups(deals)

    out = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "currency": "CAD",
        "note": "The easiest way to find the best backpacking deals in Canada",
        "retailers": existing.get("retailers", {}),
        "deals": deals,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    sitemap_path = ROOT / "sitemap.xml"
    if sitemap_path.exists():
        today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        sm = sitemap_path.read_text(encoding="utf-8")
        updated = re.sub(
            r"(<loc>https://traildrop\.ca/</loc>\s*<lastmod>)[^<]+(</lastmod>)",
            rf"\g<1>{today}\g<2>",
            sm,
            count=1,
        )
        if updated != sm:
            sitemap_path.write_text(updated, encoding="utf-8")

    print(f"[done] Wrote {len(deals)} deals to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
