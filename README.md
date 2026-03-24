# Coupon Scanner

Discover active coupon codes on Open Dining (orderexperience.net) restaurant ordering sites.

Uses Playwright to load the storefront, intercepts the real API backend, enumerates all locations, and probes each for active coupons, rewards, and promos.

## Install

```bash
pip install playwright rich
playwright install chromium
```

## Usage

```bash
# Scan all locations for a brand
python coupon_scanner.py https://brandname.orderexperience.net

# Scan + brute-force common codes (needs a /submit URL with order ID)
python coupon_scanner.py --brute https://brandname.orderexperience.net/submit/abc123?source=main_st

# Output raw JSON
python coupon_scanner.py --json https://brandname.orderexperience.net
```

## What it does

1. **Backend discovery** — Loads the page, intercepts network traffic to find the real API host and key
2. **Location enumeration** — Pulls every restaurant location from the app config
3. **Coupon scan** — Hits each location's coupon endpoint for merchant/auto-apply codes
4. **Config audit** — Checks loyalty programs, gift cards, promo banners per location
5. **Vuex state scan** — Walks the client-side NUXT/Vuex state for promo-related data
6. **Brute force** (optional) — Tests ~60 common coupon code patterns against the order API

## Supported platforms

Any restaurant using the Open Dining / OXB / Paytronix ordering platform at `*.orderexperience.net`.
