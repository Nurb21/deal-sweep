#!/usr/bin/env python3
"""Deal sweep: search deal sites for your items, compare to CamelCamelCamel price history.

Usage:
  python dealsweep.py run [--no-history]
  python dealsweep.py sites list
  python dealsweep.py sites add NAME URL [--type rss|shopify|html] [--item-selector CSS] [--title-selector CSS] [--link-selector CSS]
  python dealsweep.py sites remove NAME
  python dealsweep.py sites enable|disable NAME
  python dealsweep.py items list
  python dealsweep.py items add "query" [--max-price 50] [--min-discount 0.05]
  python dealsweep.py items remove "query"

URL with {query} = search the site per item; URL without it = browse page/feed, matched against all items.
Types: rss, shopify, html. Needs: pip install requests beautifulsoup4
"""
import argparse, csv, json, re, sys, time, urllib.parse, xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

HERE = Path(__file__).parent
CONFIG = HERE / "config.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; dealsweep/1.0)"}
PRICE_RE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})*(?:\.\d{2})?|\d+(?:\.\d{2})?)")


def load():
    return json.loads(CONFIG.read_text())


def save(cfg):
    CONFIG.write_text(json.dumps(cfg, indent=2))


def first_price(text):
    m = PRICE_RE.search(text or "")
    return float(m.group(1).replace(",", "")) if m else None


# ---------- site adapters: each returns [{title, link, price}] ----------
def build_url(site, query):
    return site["url"].replace("{query}", urllib.parse.quote_plus(query or ""))


def is_browse(site):
    return "{query}" not in site["url"]


def fetch_rss(site, query):
    url = build_url(site, query)
    r = requests.get(url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        out.append({"title": title, "link": (it.findtext("link") or "").strip(),
                    "price": first_price(title)})
    return out


def fetch_html(site, query):
    url = build_url(site, query)
    r = requests.get(url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for el in soup.select(site["item_selector"]):
        t = el.select_one(site.get("title_selector", "a")) or el
        a = el.select_one(site.get("link_selector", "a"))
        title = t.get_text(" ", strip=True)
        link = urllib.parse.urljoin(url, a["href"]) if a and a.has_attr("href") else url
        out.append({"title": title, "link": link, "price": first_price(el.get_text(" ", strip=True))})
    return out


def fetch_shopify(site, query):
    """Shopify stores: use <collection>/products.json (url may be the normal collection URL)."""
    url = build_url(site, query).split("?")[0].rstrip("/")
    if not url.endswith("products.json"):
        url += "/products.json"
    base = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(url))
    out = []
    for page in range(1, 21):  # up to 5000 products
        r = requests.get(url, headers=HEADERS, params={"limit": 250, "page": page}, timeout=20)
        r.raise_for_status()
        products = r.json().get("products", [])
        for p in products:
            v = (p.get("variants") or [{}])[0]
            price = float(v["price"]) if v.get("price") else None
            was = float(v["compare_at_price"]) if v.get("compare_at_price") else None
            title = p["title"] + (f" (was ${was:.2f})" if was else "")
            out.append({"title": title, "link": f"{base}/products/{p['handle']}", "price": price})
        if len(products) < 250:
            break
    return out


ADAPTERS = {"rss": fetch_rss, "html": fetch_html, "shopify": fetch_shopify}


# ---------- price history (best effort; CamelCamelCamel has no API) ----------
ASIN_RE = re.compile(r"/(?:dp|product|gp/product)/([A-Z0-9]{10})")


CAMEL_FAILS = [0]


def camel_lowest(query, link):
    if CAMEL_FAILS[0] >= 2:  # CamelCamelCamel is blocking or down; stop wasting time
        return None, None
    res = _camel_lowest(query, link)
    if res == (None, None):
        CAMEL_FAILS[0] += 1
    return res


def _camel_lowest(query, link):
    """Return (asin, lowest_price) or (None, None). Page layout can change; verify on your PC."""
    asin = None
    m = ASIN_RE.search(link or "")
    try:
        if m:
            asin = m.group(1)
        else:
            s = requests.get("https://camelcamelcamel.com/search?sq=" + urllib.parse.quote_plus(query),
                             headers=HEADERS, timeout=8)
            m = ASIN_RE.search(s.text)
            asin = m.group(1) if m else None
        if not asin:
            return None, None
        p = requests.get(f"https://camelcamelcamel.com/product/{asin}", headers=HEADERS, timeout=8)
        text = BeautifulSoup(p.text, "html.parser").get_text(" ", strip=True)
        m = re.search(r"Lowest[^$]{0,40}\$\s?([\d,]+\.\d{2})", text)
        return asin, (float(m.group(1).replace(",", "")) if m else None)
    except requests.RequestException:
        return None, None


def enrich(d):
    """Open a deal post; return (price, amazon_url) found on the page. Best effort."""
    try:
        r = requests.get(d["link"], headers=HEADERS, timeout=8)
        soup = BeautifulSoup(r.text, "html.parser")
        text = soup.get_text(" ", strip=True)
        i = text.find(d["title"][:30])
        price = first_price(text[i:i + 400] if i >= 0 else text[:2000])
        amazon = None
        for a in soup.find_all("a", href=True):
            h = a["href"]
            if ASIN_RE.search(h):
                amazon = h
            elif "amzn.to" in h or "amzn.com" in h:
                try:
                    amazon = requests.head(h, allow_redirects=True, timeout=15, headers=HEADERS).url
                except requests.RequestException:
                    pass
            if amazon:
                break
        return price, amazon
    except requests.RequestException:
        return None, None


# ---------- sweep ----------
def words_match(query, title):
    t = title.lower()
    return all(w in t for w in query.lower().split())


def run(use_history=True, write_csv=True, json_out=None, only_query=None, only_max=None):
    cfg = load()
    if only_query:
        cfg["items"] = [{"query": only_query, "min_discount_vs_low": 0.05, **({"max_price": only_max} if only_max else {})}]
    rows = []
    for site in [s for s in cfg["sites"] if s.get("enabled", True)]:
        adapter = ADAPTERS.get(site["type"])
        cache = None
        print(f"[{site['name']}] checking...", flush=True)
        for item in cfg["items"]:
            try:
                if is_browse(site):
                    if cache is None:
                        cache = adapter(site, "")
                    results = cache
                else:
                    results = adapter(site, item["query"])
            except Exception as e:
                print(f"[{site['name']}] fetch failed: {e}", file=sys.stderr)
                if is_browse(site):
                    break
                continue
            for d in results:
                if not words_match(item["query"], d["title"]):
                    continue
                if d["price"] is None and site.get("enrich") and "amazon" not in d:
                    d["price"], d["amazon"] = enrich(d)
                    time.sleep(cfg["history"].get("delay_seconds", 2))
                if d["price"] is not None and d["price"] > item.get("max_price", float("inf")):
                    continue
                row = {"site": site["name"], "query": item["query"], "title": d["title"],
                       "price": d["price"] if d["price"] is not None else "", "link": d["link"],
                       "asin": "", "camel_low": "",
                       "verdict": "UNVERIFIED" if d["price"] is not None else "NO PRICE IN LISTING"}
                if d["price"] is not None and use_history and cfg["history"]["enabled"]:
                    asin, low = camel_lowest(item["query"], d.get("amazon") or d["link"])
                    time.sleep(cfg["history"].get("delay_seconds", 2))
                    row["asin"], row["camel_low"] = asin or "", low or ""
                    if low:
                        tol = item.get("min_discount_vs_low", 0.05)
                        row["verdict"] = "GREAT (at/near low)" if d["price"] <= low * (1 + tol) else "meh (above low)"
                rows.append(row)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    out = HERE / f"sweep-{stamp}.csv"
    if json_out:
        Path(json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(json_out).write_text(json.dumps({"updated": datetime.now().isoformat(timespec="seconds"), "query": only_query or "",
                                              "rows": rows}, indent=1))
    if rows and write_csv:
        with out.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader(); w.writerows(rows)
    rows.sort(key=lambda r: (not r["verdict"].startswith("GREAT"), r["price"] if r["price"] != "" else 1e9))
    for r in rows:
        print(f"{r['verdict']:<20} ${r['price']!s:<8} {r['site']:<12} {r['title'][:70]}\n    {r['link']}")
    print(f"\n{len(rows)} match(es)." + (f" Saved {out.name}" if rows and write_csv else ""))


# ---------- CLI ----------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("--no-history", action="store_true")
    r.add_argument("--json-out"); r.add_argument("--no-csv", action="store_true")
    r.add_argument("--query"); r.add_argument("--max-price", type=float)
    s = sub.add_parser("sites"); ss = s.add_subparsers(dest="act", required=True)
    ss.add_parser("list")
    a = ss.add_parser("add"); a.add_argument("name"); a.add_argument("url")
    a.add_argument("--type", default="rss", choices=ADAPTERS)
    a.add_argument("--item-selector"); a.add_argument("--title-selector"); a.add_argument("--link-selector")
    for n in ("remove", "enable", "disable"):
        ss.add_parser(n).add_argument("name")
    i = sub.add_parser("items"); isub = i.add_subparsers(dest="act", required=True)
    isub.add_parser("list")
    ia = isub.add_parser("add"); ia.add_argument("query")
    ia.add_argument("--max-price", type=float); ia.add_argument("--min-discount", type=float, default=0.05)
    isub.add_parser("remove").add_argument("query")
    args = ap.parse_args()

    if args.cmd == "run":
        return run(not args.no_history, not args.no_csv, args.json_out, args.query, args.max_price)
    cfg = load()
    if args.cmd == "sites":
        if args.act == "list":
            for x in cfg["sites"]:
                print(("ON " if x.get("enabled", True) else "off"), x["name"], x["type"], x["url"])
        elif args.act == "add":
            if args.type == "html" and not args.item_selector:
                sys.exit("html sites need --item-selector")
            site = {"name": args.name, "enabled": True, "type": args.type, "url": args.url}
            for k in ("item_selector", "title_selector", "link_selector"):
                if getattr(args, k): site[k] = getattr(args, k)
            cfg["sites"] = [x for x in cfg["sites"] if x["name"].lower() != args.name.lower()] + [site]
        else:
            hit = [x for x in cfg["sites"] if x["name"].lower() == args.name.lower()]
            if not hit: sys.exit("no such site")
            if args.act == "remove": cfg["sites"].remove(hit[0])
            else: hit[0]["enabled"] = args.act == "enable"
    else:
        if args.act == "list":
            for x in cfg["items"]: print(x)
        elif args.act == "add":
            it = {"query": args.query, "min_discount_vs_low": args.min_discount}
            if args.max_price: it["max_price"] = args.max_price
            cfg["items"].append(it)
        else:
            cfg["items"] = [x for x in cfg["items"] if x["query"].lower() != args.query.lower()]
    save(cfg)


if __name__ == "__main__":
    main()
