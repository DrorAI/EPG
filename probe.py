#!/usr/bin/env python3
"""בודק מקורות EPG: כמה ערוצים ישראליים יש בהם ועד איזה תאריך הלוח."""
import gzip, re, sys, time, urllib.request
import xml.etree.ElementTree as ET

URLS = """
https://af-play.com/xmltv.xml.gz
http://epg.g-cdn.app/xmltv.xml.gz
http://epg.team/tvteam.3.1.xml
http://bethoven.af-stream.com:8080/epg.xml.gz
http://epg.y666tv.cc/5.xml
https://iptv.online/epg/epg.xml.gz
https://ip-tv.dev/epg/epg.xml.gz
http://rasp.berry-stream.net:1600/epg.xml.gz
http://satbiling.com/epg/epg.xml
http://tchaikovsky.af-stream.com:8080/epg.xml.gz
http://epg.one/epg.xml.gz
https://epg.ru/epg.xml.gz
http://epg.ru/epg.xml.gz
""".split()
HEB = re.compile("[\u0590-\u05FF]")
IL = re.compile(r"(\.il|\bil\b|israel)", re.I)


def probe(url):
    t0 = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        head = r.read(2)
        gz = head == b"\x1f\x8b"
        class Chain:  # מחזיר את שני הבתים שכבר נקראו
            def __init__(s): s.h = head
            def read(s, n=-1):
                if s.h:
                    h, s.h = s.h, b""
                    return h + (r.read(n - len(h)) if n > 0 else r.read())
                return r.read(n)
        f = gzip.GzipFile(fileobj=Chain()) if gz else Chain()
        total, il, il_ids, last, root = 0, 0, set(), "", None
        for ev, el in ET.iterparse(f, events=("start", "end")):
            if root is None:
                root = el
            if ev != "end" or el.tag not in ("channel", "programme"):
                continue
            if el.tag == "channel":
                total += 1
                names = [n.text or "" for n in el.findall("display-name")]
                if any(HEB.search(n) for n in names) or IL.search(el.get("id", "")):
                    il += 1
                    il_ids.add(el.get("id"))
            elif el.get("channel") in il_ids:
                last = max(last, el.get("start", "")[:8])
            root.clear()
    return total, il, last, time.time() - t0


for u in URLS:
    try:
        total, il, last, sec = probe(u)
        print(f"{u}\n   ערוצים: {total} | ישראליים: {il} | תוכניות ישראליות עד: {last or '-'} | {sec:.0f} שניות", flush=True)
    except Exception as e:
        print(f"{u}\n   שגיאה: {str(e)[:100]}", flush=True)
