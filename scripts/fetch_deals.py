#!/usr/bin/env python3
"""
TrailDrop CA — Deal feed updater.

Refreshes data/deals.json from:
  1. Public Shopify collection JSON endpoints (e.g. Geartrade, SAIL)
  2. Affiliate network CSV feeds (AvantLink CA, Impact, Rakuten, CJ) via --csv

Uses Python 3 standard library only (no third-party packages required).
Respects HTTP errors cleanly and never attempts to bypass anti-bot protections.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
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
USER_AGENT = "TrailDropCA/1.0 (+https://example.ca/traildrop; deal-aggregator)"

CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("Tents & Shelters", ("tent", "tarp", "bivy", "footprint", "shelter", "hammock", "stake", "guyline")),
    ("Sleeping Pads", ("sleeping pad", "sleeping mat", "air mattress", "foam mat", "tensor", "neoair", "switchback", "zoom ul", "pillow")),
    ("Sleeping Bags & Quilts", ("sleeping bag", "quilt", "mummy bag", "bag liner", "revelation", "enigma", "disco", "solar eco", "solar ultra")),
    ("Backpacks", ("backpack", "daypack", "pack ", " rucksack", "fastpack", "talon", "atmos", "aether", "amber", "kyte", "miko")),
    ("Camp Kitchen", ("stove", "pot", "kettle", "cook set", "cookware", "spork", "cutlery", "bottle", "reservoir", "filter", "hydration", "mug", "cup")),
    ("Footwear", ("boot", "trail run", "hiking shoe", "trail shoe", "hiker", "sandal", "gtx", "moab", "challenger", "timp", "norvan", "aequilibrium")),
    ("Apparel & Rain Gear", ("jacket", "hoody", "hoodie", "rain pant", "pant", "fleece", "merino", "base layer", "tee", "shirt", "vest", "parka", "anorak")),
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
    m = re.search(r"\b(\d{1,3})\s*(?:\+\s*\d+\s*)?l\b", title, re.I)
    if not m:
        return None
    val = int(m.group(1))
    return val if 5 <= val <= 130 else None


def extract_temp_c(title: str) -> int | None:
    m = re.search(r"(-?\d{1,2})\s*°?\s*c\b", title, re.I)
    return int(m.group(1)) if m else None


def extract_gender(text: str) -> str:
    low = text.lower()
    if "women" in low or "wmns" in low or "sl " in low:
        return "Women's"
    if "men's" in low or "mens" in low or " men" in low:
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


def fetch_shopify_source(src: dict[str, Any], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    deals: list[dict[str, Any]] = []
    retailer = src["retailer"]
    base = src["baseUrl"].rstrip("/")
    collection = src["collection"]
    max_pages = int(src.get("maxPages", 3))
    min_disc = int(cfg.get("minDiscountPct", 10))
    ca_brands = {b.lower() for b in cfg.get("canadianBrands", [])}
    templates = cfg.get("affiliateTemplates", {})

    for page in range(1, max_pages + 1):
        endpoint = f"{base}/collections/{collection}/products.json?limit=250&page={page}"
        try:
            payload = fetch_json(endpoint)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            print(f"[warn] {retailer} page {page}: {exc}", file=sys.stderr)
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
                    sale = float(var.get("price") or 0)
                    reg = float(var.get("compare_at_price") or 0)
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
            product_url = f"{base}/products/{urllib.parse.quote(handle)}" if handle else f"{base}/collections/{collection}"
            images = prod.get("images") or []
            image_url = (images[0].get("src") or "").strip() if images else None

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
                "tempC": extract_temp_c(title),
                "season": "All-Season" if "all-season" in blob.lower() else ("Winter" if (extract_temp_c(title) or 99) <= -10 else None),
                "rating": None,
                "color": None,
                "compareGroup": None,
                "imageUrl": image_url or None,
                "url": apply_affiliate(product_url, retailer, templates, src.get("affiliateParams")),
            })

    print(f"[ok] {retailer}: fetched {len(deals)} discounted items")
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

    for csv_path in args.csv:
        for d in import_affiliate_csv(csv_path, cfg):
            merge_deal(d)

    deals = sorted(by_id.values(), key=lambda d: (-d["discountPct"], d["salePrice"]))
    assign_compare_groups(deals)

    out = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "currency": "CAD",
        "note": "Aggregated from configured Canadian outdoor retailer feeds. Verify live price and stock at checkout.",
        "retailers": existing.get("retailers", {}),
        "deals": deals,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[done] Wrote {len(deals)} deals to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
