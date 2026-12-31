#!/usr/bin/env python3
"""Build today's Daily Churn PDF into public/<token>/churn-YYYY-MM-DD.pdf."""
import base64, datetime as dt, email.message, email.utils, html, json, re, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RENDER = Path.home() / ".local/share/churn-browser/run.sh"
CACHE = ROOT / "reddit"


def fetch(url, limit=5_000_000):
    url = re.sub(r"^webcal:", "https:", url.strip())
    if not url.startswith(("http://", "https://")):
        raise ValueError("not a web address")
    req = urllib.request.Request(url, headers={"User-Agent": "DailyChurn/1.0"})
    for last in (False, True):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read(limit), r.headers.get_content_type()
        except urllib.error.HTTPError as e:
            # Reddit allows few anonymous requests: wait out its window once
            if e.code != 429 or last:
                raise
            time.sleep(90)


def plain(s):
    s = re.sub(r"(?s)<(script|style)\b.*?</\1>|<[^>]+>", " ", html.unescape(s or ""))
    return " ".join(html.unescape(s).split())


def clip(s, n):
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + "…"


def published(s):
    """RSS or Atom timestamp -> 'Dec 27, 2026', or ''."""
    for parse in (email.utils.parsedate_to_datetime, dt.datetime.fromisoformat):
        try:
            return f"{parse(s.strip()):%b %-d, %Y}"
        except (TypeError, ValueError):
            pass
    return ""


def parse_feed(data):
    """RSS 2.0 or Atom -> [{title, summary, image, link, date}]."""
    out = []
    for item in ET.fromstring(data).iter():
        if item.tag.split("}")[-1] not in ("item", "entry"):
            continue
        f, image, link = {}, None, ""
        for c in item:
            tag = c.tag.split("}")[-1]
            if tag == "link" and c.get("rel", "alternate") == "alternate":
                url = (c.get("href") or c.text or "").strip()
                if url.startswith(("http://", "https://")):
                    link = link or url
            f.setdefault(tag, c.text or "")
            if tag in ("content", "thumbnail", "enclosure") and c.get("url") and "audio" not in c.get("type", ""):
                image = image or c.get("url")
        body = max((f.get(k, "") for k in ("encoded", "content", "description", "summary")), key=len)
        m = re.search(r"""<img[^>]+src=["'](https?://[^"']+)""", body)
        out.append({"title": plain(f.get("title")),
                    # Reddit signs every post "submitted by /u/name [link] [comments]"
                    "summary": re.sub(r"\s*submitted by /u/.*\[comments\]$", "", plain(body)),
                    "image": image or (html.unescape(m[1]) if m else None), "link": link,
                    "date": published(f.get("pubDate") or f.get("published") or f.get("updated") or "")})
    return [i for i in out if i["title"] and not i["summary"].startswith("Become a paid subscriber")]


def cached(url):
    return CACHE / (re.sub(r"\W+", "_", url) + ".xml")


def save_reddit(cfg):
    """Reddit refuses most anonymous requests: try through the day and keep the last good copy."""
    CACHE.mkdir(exist_ok=True)
    urls = [u for feeds in cfg["sections"].values() for u in feeds if "reddit.com/" in u]
    for n, url in enumerate(urls):
        if n:
            time.sleep(90)
        data = attempt(url, lambda: fetch(url)[0])
        if data and attempt(url, lambda: parse_feed(data)):
            tmp = cached(url).with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(cached(url))
            print("saved", url)


def feed(url):
    """A saved copy up to 3 days old, otherwise the live feed."""
    p = cached(url)
    if p.exists() and time.time() - p.stat().st_mtime < 3 * 86400:
        return p.read_bytes()
    return fetch(url)[0]


def pictures(data):
    """Newest post of a picture feed: its title, link and every image in it."""
    item = ET.fromstring(data).find("channel/item")
    body = max((c.text or "" for c in item), key=len)
    return {"title": plain(item.findtext("title")), "link": item.findtext("link", "").strip(),
            "images": [html.unescape(u) for u in re.findall(r"""<img\s(?:[^>]*?\s)?src=["'](https?://[^"']+)""", body)]}


def data_uri(url):
    try:
        data, kind = fetch(url, 20_000_000)
        if kind.startswith("image/"):
            # photos arrive at camera size; shrink to the page width
            jpg = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf", "scale='min(800,iw)':-2,format=yuvj420p",
                                  "-frames:v", "1", "-f", "mjpeg", "pipe:1"],
                                 input=data, capture_output=True, check=True, timeout=60).stdout
            # tracking pixels come out as a few hundred bytes
            if len(jpg) > 3000:
                return "data:image/jpeg;base64," + base64.b64encode(jpg).decode()
    except Exception as e:
        print("image skipped:", e, file=sys.stderr)


def events(ics, start, days, tz):
    """[(date, 'HH:MM' or '', title, place)] including repeats, soonest first."""
    import icalendar, recurring_ical_events
    cal = icalendar.Calendar.from_ical(ics)
    end = start + dt.timedelta(days=days)
    out = []
    for e in recurring_ical_events.of(cal).between(start, end):
        when = e["DTSTART"].dt
        if isinstance(when, dt.datetime):
            when = when.astimezone(tz) if when.tzinfo else when
            day, time = when.date(), when.strftime("%-I:%M %p")
        else:
            day, time, when = when, "", None
        # an all-day or overnight event that began earlier still counts for today
        day = max(day, start)
        out.append((day, when.hour * 60 + when.minute if when else -1, time,
                    str(e.get("SUMMARY", "Busy")), str(e.get("LOCATION", ""))))
    return [(d, t, s, p) for d, _, t, s, p in sorted(out) if d < end]


def weather(place):
    q = urllib.parse.urlencode({"name": place, "count": 1})
    g = json.loads(fetch("https://geocoding-api.open-meteo.com/v1/search?" + q)[0])["results"][0]
    q = urllib.parse.urlencode({
        "latitude": g["latitude"], "longitude": g["longitude"], "timezone": "auto", "forecast_days": 1,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "temperature_unit": "fahrenheit"})
    d = json.loads(fetch("https://api.open-meteo.com/v1/forecast?" + q)[0])["daily"]
    code = d["weather_code"][0]
    sky = next(name for top, name in ((0, "Clear"), (3, "Cloudy"), (48, "Fog"), (67, "Rain"),
               (77, "Snow"), (82, "Showers"), (86, "Snow showers"), (99, "Thunderstorms")) if code <= top)
    return (f"{g['name']}: {sky}, high {d['temperature_2m_max'][0]:.0f}°, low {d['temperature_2m_min'][0]:.0f}°, "
            f"{d['precipitation_probability_max'][0] or 0}% precipitation")


def attempt(what, fn, default=None):
    """One dead source must not stop the paper."""
    try:
        return fn()
    except Exception as e:
        print(f"{what} failed: {type(e).__name__}: {e}", file=sys.stderr)
        return default


def fresh(items, seen, today):
    """Drop stories that were in an earlier day's paper; a same-day rebuild keeps them."""
    return [i for i in items if seen.get(i["link"] or i["title"], str(today)) == str(today)]


def headline(item, cls=""):
    """Only the headline is a link (QR code on the Kobo): tapping elsewhere still turns the page."""
    title = html.escape(item["title"])
    if item["link"]:
        title = f'<a href="{html.escape(item["link"])}">{title}</a>'
    return f"<h2{cls}>{title}</h2>"


def photo(item):
    uri = item["image"] and data_uri(item["image"])
    return f'<img src="{uri}">' if uri else ""


def render_html(cfg, today, seen):
    """(page, keys of the stories in it)"""
    esc = html.escape
    sections = []
    for name, feeds in cfg["sections"].items():
        lists = [attempt(u, lambda: parse_feed(feed(u)), []) for u in feeds]
        # alternate between feeds so one source doesn't fill the section
        items = [l[i] for i in range(cfg["stories"]) for l in lists if i < len(l)]
        sections.append((name, fresh(items[:cfg["stories"]], seen, today)))

    wx = attempt("weather", lambda: weather(cfg["place"]), "Weather unavailable")
    quote = attempt("quote", lambda: json.loads(fetch("https://zenquotes.io/api/today")[0])[0])

    # quiet sections are left out
    sections = [(name, items) for name, items in sections if items]
    lead = sections[0][1][0] if sections else {"title": "No new stories today", "summary": "", "image": None, "link": ""}
    body = [f"""<header><h1>{esc(cfg['title'])}</h1><div class="date">{today:%A, %B %-d, %Y}</div></header>
{headline(lead, ' class="lead"')}{photo(lead)}
<p>{esc(clip(lead['summary'], 230))}</p><div class="wx">{esc(wx)}</div>"""]

    day = ["<section><h3>Your Day</h3>"]
    if cfg.get("calendar"):
        evs = attempt("calendar", lambda: events(fetch(cfg["calendar"])[0], today, 4, None))
        if evs is None:
            day.append("<p>The calendar could not be read today.</p>")
        else:
            for d in (today + dt.timedelta(days=i) for i in range(4)):
                day.append(f"<h4>{'Today' if d == today else f'{d:%A, %b %-d}'}</h4>")
                rows = [f"<p class='ev'><b>{esc(t or 'All day')}</b> {esc(s)}"
                        f"{f' <i>{esc(p)}</i>' if p else ''}</p>" for ed, t, s, p in evs if ed == d]
                day += rows or ["<p class='ev'>Nothing scheduled.</p>"]
    if quote:
        day.append(f"<blockquote>{esc(quote['q'])}<cite>{esc(quote['a'])} · zenquotes.io</cite></blockquote>")
    body.append("".join(day) + "</section>")

    body.append('<div class="news">')
    for name, items in sections:
        # the lead is already on the front page
        rows = "".join(
            f"<article>{headline(i)}<small>{i['date']}</small>{photo(i)}<p>{esc(clip(i['summary'], 220))}</p></article>"
            for i in items if i is not lead)
        if rows:
            body.append(f"<h3>{esc(name)}</h3>{rows}")
    body.append("</div>")

    keys = [i["link"] or i["title"] for _, items in sections for i in items]
    if cfg.get("pictures"):
        post = attempt("pictures", lambda: pictures(fetch(cfg["pictures"])[0]))
        # each edition is printed once
        if post and fresh([post], seen, today):
            imgs = "".join(f'<img src="{u}">' for u in map(data_uri, post["images"]) if u)
            if imgs:
                body.append(f'<div class="pics">{headline(post)}{imgs}</div>')
                keys.append(post["link"] or post["title"])

    font = base64.b64encode((ROOT / "masthead.ttf").read_bytes()).decode()
    # 1072x1448 at 300 dpi: the 6" Kobo Clara
    page = f"""<!doctype html><meta charset="utf-8"><title>{esc(cfg["title"])} · {today:%A, %b %-d}</title><style>
@font-face {{ font-family: mast; src: url(data:font/ttf;base64,{font}) }}
@page {{ size: 3.57in 4.83in; margin: .17in }}
body {{ font: 9.5pt/1.3 'Bitstream Charter', 'Liberation Serif', serif; margin: 0 }}
header {{ text-align: center; border-bottom: 2px solid #000; margin-bottom: 5pt }}
h1 {{ font: 29pt/1.1 mast, serif; margin: 0 }}
.date {{ font-size: 7pt; letter-spacing: 1px; text-transform: uppercase; border-top: .5px solid #000; padding: 2pt }}
h2 {{ font-size: 11.5pt; line-height: 1.15; margin: 0 0 3pt }}
.lead {{ font-size: 16pt; text-align: center }}
a {{ color: inherit; text-decoration: none }}
small {{ display: block; font-size: 7pt; margin-bottom: 2pt }}
article img {{ height: .9in; margin-bottom: 3pt }}
img {{ width: 100%; height: 1.55in; object-fit: cover }}
h3 {{ font-size: 17pt; font-style: italic; border-bottom: 2px solid #000; margin: 0 0 6pt }}
h4 {{ margin: 7pt 0 2pt; border-bottom: .5px solid #000 }}
p {{ margin: 0 0 4pt }} .ev {{ margin-bottom: 2pt }}
section {{ break-before: page }}
h2, h3, h4, small {{ break-after: avoid }}
.news, .pics {{ break-before: page }}
.pics img {{ height: auto; max-height: 4.3in; object-fit: contain; break-inside: avoid; margin-bottom: 6pt }}
h3 {{ margin-top: 4pt }}
article {{ break-inside: avoid; border-bottom: .5px solid #888; margin-bottom: 7pt; padding-bottom: 3pt }}
.wx {{ border-top: 1.5px solid #000; padding-top: 3pt; font-size: 8pt }}
blockquote {{ margin: 12pt 8pt; font-style: italic; font-size: 12pt; text-align: center; break-inside: avoid }}
cite {{ display: block; font-size: 7pt; margin-top: 4pt }}
</style>{"".join(body)}"""
    return page, keys


def mail(to, pdf):
    msg = email.message.EmailMessage()
    msg["To"], msg["Subject"] = to, pdf.stem
    msg.set_content("Today's paper is attached.")
    msg.add_attachment(pdf.read_bytes(), maintype="application", subtype="pdf", filename=pdf.name)
    subprocess.run(["msmtp", "--", to], input=msg.as_bytes(), check=True, timeout=120)


def main():
    cfg = json.loads((ROOT / "config.json").read_text())
    if sys.argv[1:] == ["reddit"]:
        return save_reddit(cfg)
    today = dt.date.today()
    out = ROOT / "public" / cfg["token"]
    out.mkdir(parents=True, exist_ok=True)
    # empty index pages stop the web server listing the folders (and so the token)
    for d in (out, out.parent):
        (d / "index.html").touch()
    page, part = ROOT / "today.html", out / "building.part"
    seen_file = ROOT / "seen.json"
    seen = json.loads(seen_file.read_text()) if seen_file.exists() else {}
    text, keys = render_html(cfg, today, seen)
    page.write_text(text)
    subprocess.run(["sh", str(RENDER), str(ROOT / "render.js"), str(page), str(part)], check=True, timeout=300)
    part.replace(out / f"churn-{today}.pdf")
    for key in keys:
        seen.setdefault(key, str(today))
    tmp = seen_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(seen))
    tmp.replace(seen_file)
    for old in sorted(out.glob("churn-*.pdf"))[:-7]:
        old.unlink()
    print("built", today)
    if cfg.get("email"):
        mail(cfg["email"], out / f"churn-{today}.pdf")
        print("emailed", today)


if __name__ == "__main__":
    main()
