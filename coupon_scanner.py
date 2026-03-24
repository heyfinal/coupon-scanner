#!/usr/bin/env python3
"""
Open Dining coupon discovery scanner.

Targets any restaurant on the Open Dining / OXB platform (orderexperience.net).
Loads the storefront via Playwright, intercepts the real API backend and key,
discovers all locations, and probes each for active coupons, rewards, and promos.

Usage:
    python coupon_scanner.py <url>
    python coupon_scanner.py https://hideawaypizza.orderexperience.net
    python coupon_scanner.py https://somepizza.orderexperience.net/submit/abc123?source=main_st
    python coupon_scanner.py --brute <url>   # also brute-force common codes (slower)
"""

import asyncio
import argparse
import json
import os
import re
import sys
from urllib.parse import urlparse

try:
    from playwright.async_api import async_playwright
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "playwright"])
    subprocess.check_call([sys.executable, "-m", "playwright", "install", "chromium"])
    from playwright.async_api import async_playwright

try:
    from rich.console import Console
    from rich.table import Table
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "rich"])
    from rich.console import Console
    from rich.table import Table

console = Console()

PROMO_KEYWORDS = re.compile(
    r"coupon|promo|discount|reward|loyalty|offer|deal|percent.off|bogo",
    re.IGNORECASE,
)

COMMON_CODES = [
    "WELCOME", "WELCOME10", "WELCOME15", "WELCOME20", "FIRST", "FIRSTORDER",
    "FREE", "FREEDELIVERY", "FREEDEL", "PICKUP", "PICKUP10",
    "SAVE10", "SAVE15", "SAVE20", "SAVE25", "SAVE50",
    "10OFF", "15OFF", "20OFF", "25OFF", "50OFF",
    "BOGO", "BOGOFREE", "HALFOFF", "LUNCH", "DINNER",
    "FAMILY", "FAMILYDEAL", "GAMEDAY", "PARTY",
    "APP", "APPONLY", "ONLINE", "ONLINE10",
    "LOYALTY", "REWARD", "BIRTHDAY", "HAPPYHOUR",
    "TRYUS", "NEWYEAR", "SUMMER", "FALL", "WINTER", "SPRING",
    "THANKYOU", "THANKS", "VIP", "SPECIAL", "DEAL",
    "EARLYBIRD", "LATENIGHT", "STUDENT", "TEACHER", "MILITARY",
]


async def discover_backend(page, target_url: str) -> dict:
    """Load the target URL, intercept traffic, and extract the real API host, key, app ID, and restaurant IDs."""
    discovered = {
        "api_host": None,
        "api_key": None,
        "app_id": None,
        "app_name": None,
        "restaurant_ids": [],
    }

    api_pattern = re.compile(r"(https://[^/]+)/api/v1/")
    key_pattern = re.compile(r"[?&]key=([a-f0-9]{30,})")

    async def on_response(response):
        url = response.url
        m = api_pattern.search(url)
        if m and not discovered["api_host"]:
            discovered["api_host"] = m.group(1)
        km = key_pattern.search(url)
        if km and not discovered["api_key"]:
            discovered["api_key"] = km.group(1)

    page.on("response", on_response)

    # Navigate to the base domain (locations page) to get app-level config
    parsed = urlparse(target_url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"

    console.print(f"\n[bold cyan]Discovering backend for {parsed.netloc}...[/]")
    try:
        await page.goto(base_url, wait_until="networkidle", timeout=60000)
    except Exception:
        # Fallback: try the original URL directly
        console.print("  [yellow]Base URL slow, trying target URL directly...[/]")
        await page.goto(target_url, wait_until="networkidle", timeout=60000)
    await asyncio.sleep(2)

    # Extract app config from NUXT state
    try:
        app_state = await page.evaluate("""() => {
            try {
                const store = window.__NUXT__?.state || window.$nuxt?.$store?.state;
                if (!store?.app) return null;
                return JSON.stringify(store.app);
            } catch(e) { return null; }
        }""")
        if app_state:
            app = json.loads(app_state)
            inst = app.get("instance", app)
            discovered["app_id"] = inst.get("id") or app.get("appId")
            discovered["app_name"] = inst.get("name")
            discovered["restaurant_ids"] = inst.get("restaurants", [])
    except Exception:
        pass

    # If NUXT state didn't work, try extracting from intercepted API calls
    if not discovered["api_host"] or not discovered["api_key"]:
        try:
            await page.goto(target_url, wait_until="networkidle", timeout=60000)
            await asyncio.sleep(2)
        except Exception:
            pass

    page.remove_listener("response", on_response)

    if not discovered["api_host"]:
        console.print("[red]Could not discover API backend host[/]")
    if not discovered["api_key"]:
        console.print("[red]Could not discover API key[/]")

    return discovered


async def fetch_all_locations(page, backend: dict) -> list[dict]:
    """Fetch details for all restaurant locations."""
    if not backend["app_id"] or not backend["api_host"] or not backend["api_key"]:
        return []

    host = backend["api_host"]
    key = backend["api_key"]
    app_id = backend["app_id"]

    result = await page.evaluate(f"""async () => {{
        try {{
            const r = await fetch("{host}/api/v1/apps/restaurants/{app_id}?geo_sort=true&key={key}");
            if (r.ok) return await r.json();
            return [];
        }} catch(e) {{ return []; }}
    }}""")

    return result if isinstance(result, list) else []


async def scan_coupons_for_restaurant(page, backend: dict, restaurant_id: str) -> list[dict]:
    """Check the coupon endpoint for a single restaurant."""
    host = backend["api_host"]
    key = backend["api_key"]

    result = await page.evaluate(f"""async () => {{
        try {{
            const r = await fetch("{host}/api/v1/restaurants/{restaurant_id}/coupons?include_merchant=true&key={key}");
            if (r.ok) {{ const d = await r.json(); return d.coupons || []; }}
            return [];
        }} catch(e) {{ return []; }}
    }}""")

    return result if isinstance(result, list) else []


async def get_restaurant_detail(page, backend: dict, restaurant_id: str) -> dict:
    """Fetch full config for a restaurant to check promo/loyalty settings."""
    host = backend["api_host"]
    key = backend["api_key"]

    result = await page.evaluate(f"""async () => {{
        try {{
            const r = await fetch("{host}/api/v1/restaurants/{restaurant_id}?key={key}");
            if (r.ok) return await r.json();
            return {{}};
        }} catch(e) {{ return {{}}; }}
    }}""")

    return result if isinstance(result, dict) else {}


async def brute_force_codes(page, backend: dict, order_id: str, brand_name: str = "") -> list[dict]:
    """Try common coupon codes against an order's coupon endpoint."""
    host = backend["api_host"]
    key = backend["api_key"]

    # Add brand-specific codes
    codes = list(COMMON_CODES)
    if brand_name:
        slug = re.sub(r"[^a-zA-Z]", "", brand_name).upper()
        short = slug[:8]
        codes.extend([slug, f"{short}10", f"{short}20", f"{short}15", short])

    valid = []
    for code in codes:
        try:
            resp = await page.evaluate(f"""async () => {{
                try {{
                    const r = await fetch("{host}/api/v1/orders/{order_id}/coupons?key={key}", {{
                        method: "POST",
                        headers: {{ "Content-Type": "application/json", "Accept": "application/json" }},
                        body: JSON.stringify({{ "code": "{code}" }}),
                    }});
                    return {{ status: r.status, body: await r.text() }};
                }} catch(e) {{ return {{ status: 0, body: e.message }}; }}
            }}""")

            status = resp.get("status", 0)
            body = resp.get("body", "")

            if status in (200, 201):
                valid.append({"code": code, "response": body[:500], "status": "VALID"})
                console.print(f"    [bold green]HIT  {code}[/]")
            elif status == 422:
                body_lower = body.lower()
                if not any(kw in body_lower for kw in ["not found", "invalid", "does not exist"]):
                    valid.append({"code": code, "response": body[:500], "status": "recognized"})
                    console.print(f"    [yellow]MAYBE {code}: {body[:80]}[/]")
            elif status == 429:
                console.print(f"    [red]Rate limited — pausing 5s[/]")
                await asyncio.sleep(5)
        except Exception:
            pass

    return valid


async def scan_nuxt_state(page) -> list[dict]:
    """Walk the NUXT/Vuex state for promo-related data."""
    results = []
    try:
        nuxt_state = await page.evaluate("""() => {
            if (window.__NUXT__) return JSON.stringify(window.__NUXT__);
            return null;
        }""")
        if nuxt_state:
            state = json.loads(nuxt_state)
            _walk_state(state, "", results)
    except Exception:
        pass
    return results


def _walk_state(obj, path, results, depth=0):
    if depth > 8:
        return
    if isinstance(obj, dict):
        for key, val in obj.items():
            current = f"{path}.{key}" if path else key
            if PROMO_KEYWORDS.search(key):
                results.append({"path": current, "value": _trunc(val)})
            if isinstance(val, (dict, list)):
                _walk_state(val, current, results, depth + 1)
            elif isinstance(val, str) and PROMO_KEYWORDS.search(val):
                results.append({"path": current, "value": val[:200]})
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _walk_state(item, f"{path}[{i}]", results, depth + 1)


def _trunc(val, n=200):
    s = json.dumps(val, default=str) if not isinstance(val, str) else val
    return s[:n] + "..." if len(s) > n else s


def print_report(findings: dict):
    console.print("\n[bold white on blue] COUPON SCANNER RESULTS [/]\n")

    console.print(f"[bold]Brand:[/] {findings.get('app_name', 'Unknown')}")
    console.print(f"[bold]Locations scanned:[/] {findings.get('locations_scanned', 0)}")
    console.print(f"[bold]Backend:[/] {findings.get('api_host', 'Unknown')}")
    console.print()

    # Per-location results
    loc_results = findings.get("location_results", {})
    any_coupons = False

    for rid, info in loc_results.items():
        name = info.get("name", rid)
        coupons = info.get("coupons", [])
        config = info.get("config", {})

        if coupons:
            any_coupons = True
            table = Table(title=f"{name}")
            table.add_column("Code", style="bold green")
            table.add_column("Name")
            table.add_column("Discount")
            table.add_column("Auto-Apply")
            table.add_column("Type")
            for c in coupons:
                table.add_row(
                    str(c.get("code", "?")),
                    str(c.get("name", "")),
                    str(c.get("discount", c.get("check_discount", ""))),
                    str(c.get("auto_apply", "")),
                    "store" if c.get("store_discount") else "code",
                )
            console.print(table)

    if not any_coupons:
        console.print("[yellow]No active coupons found at any location[/]")

    # Loyalty info
    loyalty_locations = [
        (info["name"], info["config"].get("loyalty"))
        for info in loc_results.values()
        if info.get("config", {}).get("loyalty")
    ]
    if loyalty_locations:
        console.print(f"\n[bold]Loyalty Programs:[/]")
        for name, loyalty in loyalty_locations:
            console.print(f"  {name}: {json.dumps(loyalty, default=str)[:200]}")

    # Brute force
    brute = findings.get("brute_force_results", [])
    if brute:
        table = Table(title="Brute Force Hits")
        table.add_column("Code", style="bold green")
        table.add_column("Status")
        table.add_column("Response")
        for b in brute:
            table.add_row(b["code"], b["status"], b.get("response", "")[:80])
        console.print(table)

    # NUXT state
    nuxt = findings.get("nuxt_state_promos", [])
    if nuxt:
        console.print(f"\n[bold]Vuex State — {len(nuxt)} promo-related entries:[/]")
        for p in nuxt[:15]:
            console.print(f"  [cyan]{p['path']}[/] = {p['value']}")


async def run(target_url: str, do_brute: bool = False):
    findings = {
        "target_url": target_url,
        "api_host": None,
        "app_name": None,
        "locations_scanned": 0,
        "location_results": {},
        "nuxt_state_promos": [],
        "brute_force_results": [],
    }

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/125.0.0.0 Safari/537.36"
            )
        )
        page = await ctx.new_page()

        # Phase 1: Discover backend
        backend = await discover_backend(page, target_url)
        findings["api_host"] = backend["api_host"]
        findings["app_name"] = backend["app_name"]

        if not backend["api_host"] or not backend["api_key"]:
            console.print("[bold red]Failed to discover API backend. Is this an Open Dining site?[/]")
            await browser.close()
            return findings

        console.print(f"[green]Backend: {backend['api_host']}[/]")
        console.print(f"[green]App: {backend['app_name']} ({backend['app_id']})[/]")
        console.print(f"[green]Locations: {len(backend['restaurant_ids'])}[/]")

        # Phase 2: Fetch all location details
        console.print(f"\n[bold cyan]Fetching location details...[/]")
        locations = await fetch_all_locations(page, backend)
        name_map = {loc.get("id", ""): loc.get("name", "Unknown") for loc in locations}

        # Phase 3: Scan each location for coupons
        console.print(f"\n[bold cyan]Scanning {len(backend['restaurant_ids'])} locations for coupons...[/]")
        for rid in backend["restaurant_ids"]:
            name = name_map.get(rid, rid)
            coupons = await scan_coupons_for_restaurant(page, backend, rid)

            # Get restaurant config (sample first 5 + any with coupons)
            config = {}
            if coupons or backend["restaurant_ids"].index(rid) < 5:
                detail = await get_restaurant_detail(page, backend, rid)
                config = {
                    "allow_coupons": detail.get("allow_coupons"),
                    "gift_card_enabled": detail.get("gift_card_enabled"),
                    "loyalty": detail.get("loyalty"),
                    "promo_banner": detail.get("promo_banner"),
                    "announcement": detail.get("announcement"),
                }

            findings["location_results"][rid] = {
                "name": name,
                "coupons": coupons,
                "config": config,
            }

            status = f"[bold green]{len(coupons)} coupon(s)![/]" if coupons else "[dim]none[/]"
            console.print(f"  {name:50s} {status}")

        findings["locations_scanned"] = len(backend["restaurant_ids"])

        # Phase 4: NUXT state scan
        console.print(f"\n[bold cyan]Scanning Vuex state for promo data...[/]")
        findings["nuxt_state_promos"] = await scan_nuxt_state(page)
        console.print(f"  Found {len(findings['nuxt_state_promos'])} promo-related entries")

        # Phase 5: Brute force (optional)
        if do_brute:
            # Need an order session — navigate to a submit page
            console.print(f"\n[bold cyan]Brute-forcing common codes...[/]")
            await page.goto(target_url, wait_until="networkidle", timeout=30000)
            await asyncio.sleep(2)

            # Extract order ID from intercepted traffic or URL
            parsed = urlparse(target_url)
            path_parts = [p for p in parsed.path.split("/") if p]
            order_id = None
            for part in path_parts:
                if len(part) == 24 and re.match(r"^[a-f0-9]{24}$", part):
                    order_id = part
                    break

            if order_id:
                brand = re.sub(r"\.orderexperience\.net$", "", parsed.netloc)
                findings["brute_force_results"] = await brute_force_codes(
                    page, backend, order_id, brand
                )
                console.print(f"  Tested {len(COMMON_CODES)} codes, {len(findings['brute_force_results'])} hits")
            else:
                console.print("  [yellow]No order ID in URL — pass a /submit/<id> URL for brute force[/]")

        await browser.close()

    # Report
    print_report(findings)

    # Save results
    out_dir = os.path.dirname(os.path.abspath(__file__))
    slug = urlparse(target_url).netloc.replace(".orderexperience.net", "").replace(".", "_")
    out_path = os.path.join(out_dir, f"scan_{slug}.json")
    with open(out_path, "w") as f:
        json.dump(findings, f, indent=2, default=str)
    console.print(f"\n[dim]Raw findings saved to {out_path}[/]")

    return findings


def main():
    parser = argparse.ArgumentParser(
        description="Discover active coupon codes on Open Dining (orderexperience.net) restaurant sites."
    )
    parser.add_argument("url", help="Target URL (e.g., https://brandname.orderexperience.net)")
    parser.add_argument("--brute", action="store_true", help="Also brute-force common coupon codes (requires /submit/<id> URL)")
    parser.add_argument("--json", action="store_true", help="Output raw JSON instead of formatted report")
    args = parser.parse_args()

    if "orderexperience.net" not in args.url and "opendining" not in args.url:
        console.print("[yellow]Warning: URL doesn't look like an Open Dining site. Proceeding anyway...[/]")

    findings = asyncio.run(run(args.url, do_brute=args.brute))

    if args.json:
        print(json.dumps(findings, indent=2, default=str))


if __name__ == "__main__":
    main()
