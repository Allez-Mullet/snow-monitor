"""Snowfall monitor: read sites, keep history, send phone pushes, write docs/index.html."""
import csv, html, io, json, os, re, sys, urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

HISTORY = "history.json"
UA = {"User-Agent": "Mozilla/5.0 (personal snow monitor)"}


def today():
    return datetime.now(ZoneInfo("America/Denver")).date()


def now():
    return datetime.now(ZoneInfo("America/Denver")).replace(tzinfo=None)


def when(key):
    """Reading keys are 'YYYY-MM-DD' (resorts) or 'YYYY-MM-DD HH:MM' (depth), Mountain time."""
    return datetime.fromisoformat(key)


def fetch(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def render(url):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.goto(url, timeout=60000)
        pg.wait_for_timeout(10000)
        text = pg.inner_text("body")
        b.close()
    return text


def strip_tags(s):
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s)))


def find(pattern, text):
    m = re.search(pattern, text, re.I | re.S)
    if not m:
        raise ValueError("expected text not found; page layout may differ")
    return m.group(1)


def month_day(s):
    """'Dec 22' -> most recent such date."""
    d = datetime.strptime(f"{s} {today().year}", "%b %d %Y").date()
    return d.replace(year=d.year - 1) if d > today() + timedelta(days=2) else d


def read_snotel(site):
    """Seven days of hourly snow depth. NRCS stamps hourly data in Pacific Standard Time."""
    url = ("https://wcc.sc.egov.usda.gov/reportGenerator/view_csv/customSingleStationReport/hourly/"
           f"{site['station']}/-167,0/SNWD::value")
    out = {}
    for r in csv.reader(io.StringIO(fetch(url))):
        if len(r) >= 2 and re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d$", r[0]) and r[1].strip():
            depth = float(r[1])
            if 0 <= depth < 500:
                key = (when(r[0]) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
                out[key] = {"depth": depth}
    if not out:
        raise ValueError("no snow depth rows")
    return out


def parse_resort(name, text):
    if name.startswith("Wolf"):
        d = find(r"Updated:\s*([A-Z][a-z]{2} \d{1,2}, \d{4})", text)
        d = datetime.strptime(d, "%b %d, %Y").date()
        new = find(r"Snowfall in the last.{0,40}?24 hours\s*(\d+(?:\.\d+)?)", text)
    elif name.startswith("Monarch"):
        d = month_day(find(r"Report Last Updated:\s*([A-Z][a-z]{2} \d{1,2})", text))
        new = find(r"(\d+(?:\.\d+)?)\s*\"\s*new snow in 24 hr", text)
    else:  # Ski Santa Fe: label not yet confirmed against the live page
        d = today()
        new = find(r"24[ -]?(?:HR|HOUR)S?\D{0,20}?(\d+(?:\.\d+)?)\s*\"", text)
    return {d.isoformat(): {"new": float(new)}}


def read_site(site):
    if site["type"] == "snotel":
        return read_snotel(site)
    if site["type"] == "depth_page":
        text = strip_tags(fetch(site["url"]))
        m = re.search(re.escape(site["section"]) + r".{0,250}?Date/Time:\s*(\d\d/\d\d/\d{4} \d{1,2}:\d\d [AP]M).{0,120}?Snow Depth:\s*(\d+)", text)
        if not m:
            raise ValueError("station block not found")
        d = datetime.strptime(m[1], "%m/%d/%Y %I:%M %p").strftime("%Y-%m-%d %H:%M")
        return {d: {"depth": float(m[2])}}
    if "skisantafe" in site["url"]:
        return parse_resort(site["name"], render(site["url"]))
    return parse_resort(site["name"], strip_tags(fetch(site["url"])))


def gains_since(readings, start):
    """New snow per reading from go-live.
    Depth sites: 3-reading median removes spikes; a change under 2 inches is ignored as jitter."""
    keys = sorted(readings, key=when)
    out, ref = {}, None
    for i, k in enumerate(keys):
        r = readings[k]
        if "new" in r:
            if k >= start[:10]:
                out[k] = r["new"]
            continue
        window = sorted(readings[j]["depth"] for j in keys[max(0, i - 2):i + 1])
        depth = window[len(window) // 2]
        gain = 0.0
        if ref is None or when(k) <= when(start):
            ref = depth
        elif abs(depth - ref) >= 2:
            gain = max(0.0, depth - ref)
            ref = depth
        if when(k) >= when(start):
            out[k] = gain
    return out


def push(title, body):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        print("NTFY_TOPIC not set; would send:", title, "|", body)
        return False
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=body.encode(), headers={"Title": title})
    urllib.request.urlopen(req, timeout=30)
    return True


def chart(gains):
    if not gains:
        return "<p>No readings yet.</p>"
    total, pts = 0, []
    for d in sorted(gains, key=when):
        total += gains[d]
        pts.append((when(d), total))
    first, last = pts[0][0], pts[-1][0]
    span, top = max((last - first).total_seconds(), 3600), max(total, 6)
    xy = [(40 + (d - first).total_seconds() / span * 540, 130 - v / top * 110) for d, v in pts]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in xy)
    dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3"/>' for x, y in xy) if len(xy) < 40 else ""
    return (f'<svg viewBox="0 0 600 160"><path d="M40 20V130H580" class="axis"/>'
            f'<text x="34" y="24" text-anchor="end">{top:g}"</text><text x="34" y="134" text-anchor="end">0"</text>'
            f'<text x="40" y="150">{first:%b %d}</text><text x="580" y="150" text-anchor="end">{last:%b %d}</text>'
            f'<polyline points="{line}"/>{dots}</svg>')


def report(rows, start):
    rows.sort(key=lambda r: (r["latest"] is not None, r["latest"] or 0, r["total"]), reverse=True)
    cards = []
    for r in rows:
        latest = "no current report" if r["latest"] is None else f'+{r["latest"]:g}" in last 24 h'
        err = f'<p class="err">{html.escape(r["error"])}</p>' if r["error"] else ""
        cards.append(f'<section><h2>{html.escape(r["name"])}</h2><p>{latest} &middot; {r["total"]:g}" total '
                     f'&middot; alert at {r["alert"]:g}"</p>{err}{chart(r["gains"])}</section>')
    return ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Snow monitor</title><style>body{font:16px system-ui;max-width:640px;margin:auto;padding:16px}'
            'svg{width:100%}polyline{fill:none;stroke:#1668b3;stroke-width:2}circle{fill:#1668b3}'
            '.axis{fill:none;stroke:#999}text{font-size:11px;fill:#555}.err{color:#a00}h2{margin-bottom:0}</style>'
            f'<h1>Snowfall since {start[:10]}</h1><p>Updated {datetime.now(ZoneInfo("America/Denver")):%b %d %H:%M} Mountain</p>'
            + "".join(cards))


def run(config, hist, reader=read_site):
    hist.setdefault("start", now().strftime("%Y-%m-%d %H:00"))
    hist.setdefault("sites", {})
    rows, over = [], []
    for site in config["sites"]:
        s = hist["sites"].setdefault(site["name"], {"readings": {}, "alerted": ""})
        error = ""
        try:
            s["readings"].update(reader(site))
        except Exception as e:
            error = f"Could not read: {e}"
            print(site["name"], error, file=sys.stderr)
        gains = gains_since(s["readings"], hist["start"])
        hourly = site["type"] in ("snotel", "depth_page")
        latest, key = None, None
        if gains:
            key = max(gains, key=when)
            if hourly and now() - when(key) <= timedelta(hours=24):
                latest = sum(v for k, v in gains.items() if when(k) > now() - timedelta(hours=24))
            elif not hourly and key >= (today() - timedelta(days=1)).isoformat():
                latest = gains[key]
        if latest is not None and latest >= site["alert_inches"]:
            if hourly:
                new_alert = not s["alerted"] or now() - when(s["alerted"]) >= timedelta(hours=24)
            else:
                new_alert = s["alerted"] != key
            if new_alert:
                over.append((latest, site["name"], now().strftime("%Y-%m-%d %H:%M") if hourly else key, s))
        rows.append({"name": site["name"], "latest": latest, "total": sum(gains.values()),
                     "alert": site["alert_inches"], "gains": gains, "error": error})
    if over:
        over.sort(key=lambda o: o[0], reverse=True)
        if push("Snow alert", "\n".join(f'{n}: {v:g}"' for v, n, _, _ in over)):
            for _, _, mark, s in over:
                s["alerted"] = mark
    return rows


if __name__ == "__main__":
    config = json.load(open("config.json"))
    hist = json.load(open(HISTORY)) if os.path.exists(HISTORY) else {}
    rows = run(config, hist)
    json.dump(hist, open(HISTORY, "w"), indent=1)
    os.makedirs("docs", exist_ok=True)
    open("docs/index.html", "w").write(report(rows, hist["start"]))
    failed = [r["name"] for r in rows if r["error"]]
    if failed:
        print("Failed:", ", ".join(failed))
    if len(failed) == len(rows):
        sys.exit("Every site failed")
    if "--test-push" in sys.argv:
        push("Snow monitor test", f"Read {len(rows) - len(failed)} of {len(rows)} sites. Failed: {', '.join(failed) or 'none'}")
