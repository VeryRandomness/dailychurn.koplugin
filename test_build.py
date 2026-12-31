"""Run: .venv/bin/python test_build.py"""
import datetime as dt
import build

rss = b"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>
<title>A &amp; B</title><link>https://x/a</link><pubDate>Sun, 27 Dec 2026 10:00:00 GMT</pubDate><description>short</description>
<content:encoded>&lt;p&gt;Long &lt;b&gt;body&lt;/b&gt; text&lt;img src="https://x/i.jpg"&gt;&lt;script&gt;bad()&lt;/script&gt;&lt;/p&gt;</content:encoded>
</item></channel></rss>"""
assert build.parse_feed(rss) == [{"title": "A & B", "summary": "Long body text", "image": "https://x/i.jpg", "link": "https://x/a", "date": "Dec 27, 2026"}]
atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title><link rel="self" href="https://x/self"/><link href="javascript:x"/><summary>S submitted by /u/x [link] [comments]</summary></entry></feed>'
assert build.parse_feed(atom) == [{"title": "T", "summary": "S", "image": None, "link": "", "date": ""}]

ics = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:t
BEGIN:VEVENT
UID:1
DTSTART:20261201T090000
DTEND:20261201T100000
RRULE:FREQ=WEEKLY;BYDAY=TU
SUMMARY:Class
END:VEVENT
BEGIN:VEVENT
UID:2
DTSTART;VALUE=DATE:20261228
DTEND;VALUE=DATE:20261231
SUMMARY:Trip
END:VEVENT
END:VCALENDAR
"""
assert build.events(ics, dt.date(2026, 12, 29), 2, None) == [
    (dt.date(2026, 12, 29), "", "Trip", ""),
    (dt.date(2026, 12, 29), "9:00 AM", "Class", ""),
]
old, new = {"link": "a", "title": ""}, {"link": "", "title": "b"}
assert build.fresh([old, new], {"a": "2026-12-28"}, dt.date(2026, 12, 29)) == [new]
assert build.fresh([old, new], {"a": "2026-12-29"}, dt.date(2026, 12, 29)) == [old, new]
post = build.pictures(rss)
assert post == {"title": "A & B", "link": "https://x/a", "images": ["https://x/i.jpg"]}
import os, tempfile, pathlib
with tempfile.TemporaryDirectory() as d:
    build.CACHE = pathlib.Path(d)
    build.fetch = lambda url: (rss, "")
    build.save_reddit({"sections": {"S": ["https://www.reddit.com/r/x/.rss"]}})
    build.fetch = lambda url: (b"live", "")
    assert build.feed("https://www.reddit.com/r/x/.rss") == rss
    os.utime(build.cached("https://www.reddit.com/r/x/.rss"), (0, 0))
    assert build.feed("https://www.reddit.com/r/x/.rss") == b"live"
print("ok")
