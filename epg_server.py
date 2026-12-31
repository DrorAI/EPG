#!/usr/bin/env python3
"""שרת EPG: ממזג קובצי XMLTV ומגיש אותם ב-HTTP. ללא ספריות חיצוניות."""
from datetime import datetime, timedelta
import copy, csv, gzip, html, os, re, sys, threading, time, urllib.request
import xml.etree.ElementTree as ET
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

SOURCES = [  # לפי סדר עדיפות
    "https://iptv-epg.org/files/epg-il.xml.gz",
    "https://www.open-epg.com/files/israel.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_IL1.xml.gz",
    "https://raw.githubusercontent.com/amitu20/il-epg/main/epg.xml.gz",
    "http://epg.y666tv.cc/5.xml",
    "http://bethoven.af-stream.com:8080/epg.xml.gz",
    "https://github.com/giladtavor-droid/il-tv-guide/releases/download/guide/il-week.xml.gz",
]
# גיבויים: אם הכתובת הראשית נכשלת, מנסים את אלה (אותו קובץ בשרתים אחרים)
ALTERNATES = {
    "http://bethoven.af-stream.com:8080/epg.xml.gz": [
        "http://tchaikovsky.af-stream.com:8080/epg.xml.gz",
        "http://rasp.berry-stream.net:1600/epg.xml.gz",
    ],
}
# מקורות שמוסיפים רק ערוצים שכבר קיימים, ורק ימים שאחרי הלוח הקיים
EXTEND = {"http://epg.y666tv.cc/5.xml", "http://bethoven.af-stream.com:8080/epg.xml.gz",
          "https://github.com/giladtavor-droid/il-tv-guide/releases/download/guide/il-week.xml.gz"}
ALL_ISRAELI = {"https://github.com/giladtavor-droid/il-tv-guide/releases/download/guide/il-week.xml.gz"}  # כל ערוציו ישראליים, אין צורך לסנן לפי שפה
HEBREW = re.compile("[\u0590-\u05FF]")
# ערוצים שאינם ישראליים: IL הוא גם קוד המדינה אילינוי, ויש גם ערוצים איטלקיים
EXCLUDE = re.compile(
    r"(chicago|peoria|rockford|champaign|quincy|harrisburg|carbondale|molin|urbana|bloomington"
    r"|carterville|illinois|\bUS1\b|flohoops|^event-|\bprimo\b|legame|mese degli dei"
    r"|treno dei bambini|sottosole|rapiniamo|sole 24|déireann)", re.I)
ISRAELI_ID = re.compile(r"(\.il$|\bil\b)", re.I)
COLUMNS = ["iptv-epg", "open-epg", "epgshare", "amitu20", "y666tv", "af-stream", "il-tv-guide"]  # עמודה לכל מקור, באותו סדר
PORT = int(os.environ.get("PORT", 8080))
REFRESH_HOURS = 12
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "public")


PAGE = """<!doctype html><html lang="he" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>ערוצי EPG</title>
<style>body{font-family:Arial,sans-serif;margin:16px}input{width:100%;padding:10px;font-size:16px;box-sizing:border-box}
table{border-collapse:collapse;width:100%;margin-top:12px}td,th{border:1px solid #ccc;padding:6px;text-align:right;overflow-wrap:anywhere}</style>
<h1>רשימת ערוצים</h1><p>{count} ערוצים, עודכן ב-{date}. <a href="channels.csv">הורדת CSV</a></p>
<input id="q" placeholder="חיפוש לפי שם או ID">
<table><thead><tr><th>שם הערוץ</th><th>ID</th><th>IDs חלופיים</th><th>תוכניות</th></tr></thead><tbody>{rows}</tbody></table>
<script>q.oninput=()=>{for(const r of document.querySelectorAll("tbody tr"))r.hidden=!r.textContent.toLowerCase().includes(q.value.toLowerCase())}</script>
</html>"""


def download(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (personal EPG)", "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def fetch(url):
    try:
        data = download(url)
    except Exception:
        # ניסיון נוסף עם הפרוטוקול השני (http/https)
        other = ("http://" + url[8:]) if url.startswith("https://") else ("https://" + url[7:])
        try:
            data = download(other)
        except Exception:
            raise
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return ET.fromstring(data)


def utc(s):
    """זמן התחלה/סיום של XMLTV כ-datetime ב-UTC, לצורך השוואה בין מקורות."""
    try:
        dt = datetime.strptime(s[:14], "%Y%m%d%H%M%S")
        m = re.search(r"([+-])(\d{2})(\d{2})", s[14:])
        if m:
            off = timedelta(hours=int(m[2]), minutes=int(m[3]))
            dt = dt - off if m[1] == "+" else dt + off
        return dt
    except Exception:
        return datetime.min


def norm(name):
    name = re.sub(r"\.il\b|\b(hd|fhd|sd|il)\b", "", name.lower())
    return re.sub(r"[^0-9a-zא-ת+]", "", name)


def load_map():
    """התאמות ידניות מ-channels.csv שליד הסקריפט (אם קיים)."""
    path = os.path.join(os.path.dirname(OUT), "channels.csv")
    fixed = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                for col in COLUMNS:
                    for cid in filter(None, (row.get(col) or "").split(" | ")):
                        fixed[cid] = row["ID ראשי"]
    return fixed


def build():
    channels, programmes, lookup = {}, {}, {}
    fixed = load_map()
    titles = {}
    table = os.path.join(os.path.dirname(OUT), "channels.csv")
    if os.path.exists(table):
        with open(table, encoding="utf-8-sig", newline="") as f:
            titles = {r["שם הערוץ"]: r["ID ראשי"] for r in csv.DictReader(f)}
    for name, main in titles.items():  # השמות בטבלה משמשים גם להתאמת מקורות חדשים
        lookup.setdefault(norm(name), main)
    ok = 0
    for url in SOURCES:
        root = None
        for u in [url] + ALTERNATES.get(url, []):
            try:
                root = fetch(u)
                break
            except Exception as e:
                print(f"שגיאה ב-{u}: {e}", flush=True)
        if root is None:
            continue
        ok += 1
        idmap = {}
        for ch in root.findall("channel"):
            cid = ch.get("id")
            if not cid:
                continue
            names = [n.text.strip() for n in ch.findall("display-name") if n.text and n.text.strip()]
            keys = [k for k in map(norm, names or [cid]) if k]
            if cid not in fixed and any(EXCLUDE.search(x) for x in names + [cid]):
                continue
            if url in EXTEND:  # רק ערוצים ישראליים שכבר קיימים אצלנו
                if url not in ALL_ISRAELI and not (any(HEBREW.search(n) for n in names) or ISRAELI_ID.search(cid)):
                    continue
                m = fixed.get(cid) or (cid if cid in channels else next((lookup[k] for k in keys if k in lookup), None))
                if m not in channels:
                    continue
            main = fixed.get(cid) or (cid if cid in channels else next((lookup[k] for k in keys if k in lookup), cid))
            if main not in channels:
                channels[main] = {"el": ch, "name": names[0] if names else cid, "aliases": set()}
            if main != cid:
                channels[main]["aliases"].add(cid)
            for k in keys:
                lookup.setdefault(k, main)
            idmap[cid] = main
            channels[main].setdefault("src", [set() for _ in SOURCES])[SOURCES.index(url)].add(cid)
        found = {}
        for p in root.findall("programme"):
            main = idmap.get(p.get("channel"))
            if main:
                p.set("channel", main)
                found.setdefault(main, []).append(p)
        for main, items in found.items():
            cur = programmes.get(main)
            if cur is None:
                programmes[main] = items  # המקור הראשון שיש לו לוח
            elif url in EXTEND:
                # מוסיפים רק מה שמתחיל אחרי סוף הלוח הקיים, בלי חפיפות
                end = max(max(utc(p.get("stop") or ""), utc(p.get("start") or "")) for p in cur)
                cur.extend(p for p in items if utc(p.get("start") or "") >= end)
        print(f"{url}: {len(idmap)} ערוצים", flush=True)

    if not ok or not channels:
        print("לא התקבלו נתונים, הקובץ הקודם נשמר", flush=True)
        return

    tv = ET.Element("tv", {"generator-info-name": "my-epg"})
    for cid, c in channels.items():
        el = copy.deepcopy(c["el"])
        el.set("id", cid)
        tv.append(el)
        # כפילות לפי ID חלופי, כדי שכל tvg-id בפלייליסט יתאים
        for alias in c["aliases"]:
            if alias not in channels:
                dup = copy.deepcopy(el)
                dup.set("id", alias)
                tv.append(dup)
    for cid, items in programmes.items():
        tv.extend(items)
        for alias in channels[cid]["aliases"]:
            if alias not in channels:
                for p in items:
                    dup = copy.deepcopy(p)
                    dup.set("channel", alias)
                    tv.append(dup)

    xml = ET.tostring(tv, encoding="utf-8", xml_declaration=True)
    write("epg.xml", xml)
    write("epg.xml.gz", gzip.compress(xml))

    path = os.path.join(OUT, "channels.csv")
    with open(path + ".tmp", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["שם הערוץ", "ID", "IDs חלופיים", "מספר תוכניות"])
        for cid, c in sorted(channels.items(), key=lambda x: x[1]["name"].lower()):
            w.writerow([c["name"], cid, " | ".join(sorted(c["aliases"])), len(programmes.get(cid, []))])
    os.replace(path + ".tmp", path)

    # אותה תבנית כמו channels.csv, נשמר במאגר ומתעדכן בכל בנייה
    live = os.path.join(os.path.dirname(OUT), "channels_live.csv")
    with open(live, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["שם הערוץ", "ID ראשי"] + COLUMNS + ["יש לוח"])
        for cid, c in sorted(channels.items(), key=lambda x: x[1]["name"].lower()):
            name = next((n for n, main in titles.items() if main == cid), c["name"])
            w.writerow([name, cid] + [" | ".join(sorted(x)) for x in c["src"]]
                       + ["כן" if programmes.get(cid) else "לא"])

    rows = "".join(
        "<tr><td>{}</td><td dir=ltr>{}</td><td dir=ltr>{}</td><td>{}</td></tr>".format(
            html.escape(c["name"]), html.escape(cid),
            html.escape(" | ".join(sorted(c["aliases"]))), len(programmes.get(cid, [])))
        for cid, c in sorted(channels.items(), key=lambda x: x[1]["name"].lower()))
    page = PAGE.replace("{count}", str(len(channels))).replace(
        "{date}", time.strftime("%d/%m/%Y %H:%M UTC", time.gmtime())).replace("{rows}", rows)
    write("index.html", page.encode("utf-8"))
    print(f"נוצרו {len(channels)} ערוצים", flush=True)


def write(name, data):
    path = os.path.join(OUT, name)
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.replace(path + ".tmp", path)


def refresh():
    while True:
        try:
            build()
        except Exception as e:
            print(f"הבנייה נכשלה: {e}", flush=True)
        time.sleep(REFRESH_HOURS * 3600)


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    if "--once" in sys.argv:  # בנייה חד-פעמית (GitHub Actions)
        build()
        sys.exit(0 if os.path.exists(os.path.join(OUT, "epg.xml.gz")) else 1)
    threading.Thread(target=refresh, daemon=True).start()
    print(f"השרת רץ: http://localhost:{PORT}/epg.xml.gz", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), partial(SimpleHTTPRequestHandler, directory=OUT)).serve_forever()
