# TrailDrop CA

**Live site:** https://traildrop.ca

A Canadian backpacking gear deal aggregator with multi-facet filtering, sorting, cross-retailer price comparison, product photos, side-by-side comparison, and a saved kit watchlist.

## Project Structure

- `index.html` — Responsive storefront & filter interface (Vanilla HTML/CSS/JS, zero build step)
- `styles.css` — Bespoke alpine/stone/spruce stylesheet (mobile drawer, card grid with product photos, compact table, compare modal)
- `app.js` — Client-side search, faceted filtering, cross-store matching, sorting, and watchlist (`localStorage`)
- `data/deals.json` — Normalized CAD deal catalog + retailer metadata across 18 Canadian retailers (SAIL, Geartrade, Altitude Sports, The Last Hunt, Bass Pro Shops, Mountain Warehouse, MEC, Canadian Tire, Arc'teryx, SportChek, Adotec Gear, Northern Ultralight, Atlas Outdoors, Adventure Gear Canada, and Boreal Ventures, plus metadata for monitored stores Durston Gear, Mount Trail, and Canadian Outdoor Equipment)
- `scripts/fetch_deals.py` — Zero-dependency Python 3 updater that fetches public Shopify `/collections/<handle>/products.json` and `/products.json` endpoints (with optional USD→CAD conversion via `fxRates`), server-rendered Next.js PLP catalog pages (Altitude Sports, The Last Hunt), public Squarespace `?format=json` stores (Northern Ultralight), public WooCommerce Store API v1 endpoints (Boreal Ventures), server-rendered nopCommerce category pages (Adventure Gear Canada), and/or merges affiliate CSV feeds (AvantLink CA, Impact, Rakuten, CJ) via `--csv`
- `scripts/sources.json` — Retailer feed URLs, FX rates, Canadian brand list, and affiliate link templates

## Run Locally

Serve the folder with any static file server (required so `fetch('data/deals.json')` works):

```bash
python3 -m http.server 8080
```

## Refresh Deals

Fetch live automated feeds — Geartrade, SAIL, Durston Gear, Mount Trail, Adotec Gear (Shopify), Altitude Sports and The Last Hunt (PLP), Northern Ultralight (Squarespace), Boreal Ventures (WooCommerce), and Adventure Gear Canada (nopCommerce) — merging into existing deals:

```bash
python3 scripts/fetch_deals.py --keep-existing
```

Import an affiliate network CSV export (e.g. for Atlas Outdoors, Bass Pro Shops, Canadian Tire, Mountain Warehouse, Arc'teryx, MEC, SportChek, or Canadian Outdoor Equipment):

```bash
python3 scripts/fetch_deals.py --skip-shopify --skip-plp --skip-squarespace --skip-woocommerce --skip-nopcommerce --keep-existing --csv avantlink-mec.csv
```

To automate monetization, fill in `affiliateTemplates` in `scripts/sources.json` using `{url}` as the destination placeholder, then re-run `fetch_deals.py` on a schedule (e.g. a GitHub Action or Cloud Scheduler job).

## Display Ads (Google AdSense)

Because this is a website (not a native Android/iOS app), it uses **Google AdSense** rather than Google AdMob (which is mobile-app-only). Responsive banner slots are wired for:
- Top leaderboard (`#ad-top`)
- In-feed banner every 12 deal cards
- Bottom leaderboard (`#ad-bottom`)

To enable live ads once approved by Google AdSense:
1. Replace `pub-0000000000000000` in `ads.txt` with your publisher ID.
2. In `app.js`, update `AD_CONFIG.clientId` (`ca-pub-...`), fill in `AD_CONFIG.slots`, and set `AD_CONFIG.enabled = true`.
3. To hide the dashed placeholder previews before approval, set `AD_CONFIG.previewPlaceholders = false`.
4. Update `[yourdomain.ca]` and `[hello@yourdomain.ca]` in `privacy.html`.

## Deploy to Cloudflare Pages + GitHub Actions

1. Push this repository to GitHub.
2. In the **Cloudflare Dashboard**, go to **Workers & Pages → Create → Pages → Connect to Git** and select your repo.
3. Use these build settings:
   - **Production branch:** `main`
   - **Framework preset:** `None`
   - **Build command:** *(leave blank)*
   - **Build output directory:** `.`
4. Click **Save and Deploy**. Cloudflare Pages automatically applies `_headers` and serves `ads.txt` at the root.
5. In GitHub, open the **Actions** tab to confirm `.github/workflows/refresh-deals.yml` is enabled (it runs daily at 13:00 UTC and can also be triggered manually via **Run workflow**). Whenever `data/deals.json` changes, the commit triggers an automatic Cloudflare Pages redeploy.
