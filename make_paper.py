#!/usr/bin/env python3
"""The Gat Times: render a 4-page e-ink newspaper + overnight page as PNGs.

Outputs (in ./out): page1.png .. page4.png, night.png, edition.txt
Run:  python3 make_paper.py config.json [--sample]
Secrets (env, optional): GMAIL_USER, GMAIL_APP_PASSWORD, CALENDAR_ICS_URL
"""
import json, sys, os, re, html, datetime, imaplib, email, email.header, email.utils
import urllib.request, urllib.parse, xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo
from PIL import Image, ImageDraw, ImageFont

FONT_DIR = "/usr/share/fonts/truetype/dejavu/"
def F(name, size): return ImageFont.truetype(FONT_DIR + name, int(size))
UA = {"User-Agent": "Mozilla/5.0 (GatTimes; personal e-ink newspaper)"}

def get(url, timeout=20):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()

def clean(t):
    t = re.sub(r"<[^>]+>", " ", html.unescape(t or ""))
    return re.sub(r"\s+", " ", t).strip()

# ---------------------------------------------------------------- sources
def fetch_feed(url, limit, max_age_h):
    root = ET.fromstring(get(url))
    A = "{http://www.w3.org/2005/Atom}"
    items = root.findall(".//item") or root.findall(f".//{A}entry")
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=max_age_h)
    out, seen = [], set()
    for it in items:
        title = clean(it.findtext("title") or it.findtext(f"{A}title"))
        desc = clean(it.findtext("description") or it.findtext(f"{A}summary"))
        date = it.findtext("pubDate") or it.findtext(f"{A}updated") or it.findtext(f"{A}published")
        try:
            d = email.utils.parsedate_to_datetime(date) if date and "," in date else datetime.datetime.fromisoformat(date.replace("Z", "+00:00"))
            if d.tzinfo is None: d = d.replace(tzinfo=datetime.timezone.utc)
            if d < cutoff: continue
        except Exception:
            pass
        # Google News titles end with " - Source"; move source into summary
        src = ""
        m = re.match(r"(.*) - ([^-]{2,40})$", title)
        if "news.google.com" in url and m: title, src = m.group(1), m.group(2)
        if desc.startswith(title[:30]) or "news.google.com" in url: desc = src
        key = title.lower()[:60]
        if key in seen or not title: continue
        seen.add(key); out.append({"title": title, "summary": desc})
        if len(out) >= limit: break
    return out

WMO = {0:"Clear",1:"Mostly clear",2:"Partly cloudy",3:"Overcast",45:"Fog",48:"Fog",51:"Light drizzle",53:"Drizzle",55:"Heavy drizzle",
       61:"Light rain",63:"Rain",65:"Heavy rain",66:"Freezing rain",67:"Freezing rain",71:"Light snow",73:"Snow",75:"Heavy snow",77:"Snow grains",
       80:"Showers",81:"Showers",82:"Heavy showers",85:"Snow showers",86:"Snow showers",95:"Thunderstorms",96:"Thunderstorms",99:"Thunderstorms"}
def fetch_weather(c):
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={c['lat']}&longitude={c['lon']}"
           "&current=temperature_2m,weather_code&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"
           f"&timezone={c['timezone']}&forecast_days=4")
    j = json.loads(get(url))
    days = [{"date": j["daily"]["time"][i], "code": WMO.get(j["daily"]["weather_code"][i], ""),
             "hi": round(j["daily"]["temperature_2m_max"][i]), "lo": round(j["daily"]["temperature_2m_min"][i]),
             "pop": j["daily"]["precipitation_probability_max"][i]} for i in range(len(j["daily"]["time"]))]
    return {"now": round(j["current"]["temperature_2m"]), "now_code": WMO.get(j["current"]["weather_code"], ""), "days": days}

def fetch_quote():
    j = json.loads(get("https://zenquotes.io/api/today"))
    return {"q": j[0]["q"], "a": j[0]["a"]}

def fetch_stocks(tickers):
    out = []
    for label, sym in tickers:
        j = json.loads(get(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=5d&interval=1d"))
        r = j["chart"]["result"][0]
        closes = [x for x in r["indicators"]["quote"][0]["close"] if x is not None]
        last = r["meta"].get("regularMarketPrice", closes[-1]); prev = closes[-2] if len(closes) > 1 else last
        out.append({"label": label, "price": last, "chg": (last - prev) / prev * 100 if prev else 0})
    return out

def fetch_calendar(ics_url, tz, today):
    """Very small ICS reader: today's timed + all-day events (no recurrence expansion beyond simple daily)."""
    txt = get(ics_url).decode("utf-8", "replace").replace("\r\n ", "").replace("\n ", "")
    events = []
    for block in txt.split("BEGIN:VEVENT")[1:]:
        f = {}
        for line in block.splitlines():
            if ":" in line:
                k, v = line.split(":", 1); f[k.split(";")[0]] = (k, v)
        if "DTSTART" not in f: continue
        k, v = f["DTSTART"]
        try:
            if len(v) == 8:
                d = datetime.date(int(v[:4]), int(v[4:6]), int(v[6:8])); when = "All day"
            else:
                dt = datetime.datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
                if v.endswith("Z"): dt = dt.replace(tzinfo=datetime.timezone.utc).astimezone(ZoneInfo(tz))
                d = dt.date(); when = dt.strftime("%-I:%M %p")
        except Exception:
            continue
        if d == today:
            events.append({"when": when, "what": clean(f.get("SUMMARY", ("", ""))[1].replace("\\,", ","))})
    return sorted(events, key=lambda e: (e["when"] != "All day", datetime.datetime.strptime(e["when"], "%I:%M %p") if e["when"] != "All day" else 0))

# --- newsletters over IMAP
def _text_of(msg):
    plain, htm = "", ""
    for part in msg.walk():
        ct = part.get_content_type()
        if ct not in ("text/plain", "text/html") or str(part.get("Content-Disposition", "")).startswith("attachment"): continue
        body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        if ct == "text/plain" and not plain: plain = body
        if ct == "text/html" and not htm: htm = body
    if not plain and htm:
        htm = re.sub(r"(?is)<(style|script).*?</\1>", " ", htm)
        plain = re.sub(r"<[^>]+>", "\n", htm)
    return html.unescape(plain)

JUNK = re.compile(r"(read online|view in browser|unsubscribe|sponsored|together with|presented by|forwarded|sign up|http|\[|^\W+$)", re.I)
def _lede(text):
    for para in re.split(r"\n", text):
        para = re.sub(r"[\u034f\u200c\u200b\xa0]+", " ", para); para = re.sub(r"\s+", " ", para).strip()
        if len(para) > 70 and not JUNK.search(para): return para.replace("**", "").replace("__", "")
    return ""

def fetch_newsletters(cfg_nl, hours):
    user = (os.environ.get("GMAIL_USER") or "").strip()
    pw = re.sub(r"\s+", "", os.environ.get("GMAIL_APP_PASSWORD") or "")
    if not (user and pw): print("no Gmail credentials; skipping newsletters", file=sys.stderr); return []
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)
    M = imaplib.IMAP4_SSL("imap.gmail.com"); M.login(user, pw); M.select('"[Gmail]/All Mail"', readonly=True)
    out = []
    for sec in cfg_nl["sections"]:
        items = []
        for sender in sec["senders"]:
            _, data = M.search(None, "FROM", f'"{sender}"', "SINCE", (since - datetime.timedelta(days=1)).strftime("%d-%b-%Y"))
            for num in reversed(data[0].split()[-3:]):
                _, raw = M.fetch(num, "(RFC822)")
                msg = email.message_from_bytes(raw[0][1])
                try:
                    if email.utils.parsedate_to_datetime(msg["Date"]) < since: continue
                except Exception: pass
                subj = str(email.header.make_header(email.header.decode_header(msg["Subject"] or "")))
                subj = re.sub(r"^[^\w\"'$]+", "", subj).strip()
                name = email.utils.parseaddr(str(email.header.make_header(email.header.decode_header(msg["From"] or ""))))[0].strip(" \u2013-") or sender
                name = re.sub(r"=\?[^?]+\?[bBqQ]\?[^?]*\?=", "", name).strip(" \u2013-") or sender
                lede = _lede(_text_of(msg)).replace("*", "").replace("__", "")
                items.append({"title": subj, "summary": f"{name}: {lede}"[:400]})
        if items: out.append({"name": sec["name"], "items": items})
    M.logout()
    return out

# ---------------------------------------------------------------- layout
class Page:
    def __init__(self, cfg, now, page_no, title):
        self.W, self.H = cfg["width"], cfg["height"]; self.s = self.W / 1264
        self.img = Image.new("L", (self.W, self.H), 255); self.d = ImageDraw.Draw(self.img)
        self.m = self.px(48); self.cfg = cfg; self.now = now
        self.y = self.masthead(page_no, title)
        self.bottom = self.H - self.m - self.px(60)
    def px(self, v): return int(v * self.s)
    def text_w(self, t, f): return self.d.textlength(t, font=f)
    def center(self, t, f, y, fill=0): self.d.text(((self.W - self.text_w(t, f)) / 2, y), t, font=f, fill=fill)
    def rule(self, y, w=2, x0=None, x1=None): self.d.line([(x0 or self.m, y), (x1 or self.W - self.m, y)], fill=0, width=max(1, self.px(w)))
    def wrap(self, text, f, width, max_lines):
        words, lines, cur = (text or "").split(), [], ""
        for w in words:
            t = (cur + " " + w).strip()
            if self.text_w(t, f) <= width: cur = t
            else:
                if cur: lines.append(cur)
                cur = w
            if len(lines) == max_lines: break
        if cur and len(lines) < max_lines: lines.append(cur)
        if lines and " ".join(lines) != " ".join(words):
            last = lines[-1]
            while last and self.text_w(last + "…", f) > width: last = last[:-1]
            lines[-1] = last.rstrip() + "…"
        return lines
    def masthead(self, page_no, title):
        d, m = self.d, self.m
        if page_no == 1:
            f = F("DejaVuSerif-Bold.ttf", self.px(104)); self.center(self.cfg["paper_name"], f, m - self.px(6)); y = m + self.px(122)
        else:
            f = F("DejaVuSerif-Bold.ttf", self.px(54)); d.text((m, m), self.cfg["paper_name"], font=f, fill=0)
            sf = F("DejaVuSans-Bold.ttf", self.px(26)); lab = title.upper()
            d.text((self.W - m - self.text_w(lab, sf), m + self.px(22)), lab, font=sf, fill=0); y = m + self.px(72)
        self.rule(y, 5)
        mf = F("DejaVuSerif.ttf", self.px(24))
        left = self.now.strftime("%A, %B %-d, %Y").upper(); right = f"{self.cfg['tagline']}  ·  PAGE {page_no} OF 4"
        d.text((m, y + self.px(9)), left, font=mf, fill=0); d.text((self.W - m - self.text_w(right, mf), y + self.px(9)), right, font=mf, fill=0)
        y += self.px(46); self.rule(y, 2)
        return y + self.px(24)
    def footer(self):
        f = F("DejaVuSans.ttf", self.px(20))
        t = f"Printed {self.now.strftime('%-I:%M %p')}  ·  Last 30 hours  ·  Tap screen for next page"
        yy = self.H - self.m - self.px(34); self.rule(yy, 1)
        self.center(t, f, yy + self.px(8))
    def section_bar(self, x, y, w, name):
        f = F("DejaVuSans-Bold.ttf", self.px(24))
        self.d.rectangle([x, y, x + w, y + self.px(36)], fill=0)
        self.d.text((x + self.px(10), y + self.px(4)), name.upper(), font=f, fill=255)
        return y + self.px(48)
    def story_h(self, it, w, tf, sf, tl=3, sl=2):
        t = self.wrap(it["title"], tf, w, tl); s = self.wrap(it.get("summary", ""), sf, w, sl) if it.get("summary") else []
        return t, s, len(t) * int(tf.size * 1.22) + len(s) * int(sf.size * 1.3) + self.px(20)
    def story(self, x, y, w, it, tf, sf, tl=3, sl=2):
        t, s, h = self.story_h(it, w, tf, sf, tl, sl)
        for ln in t: self.d.text((x, y), ln, font=tf, fill=0); y += int(tf.size * 1.22)
        for ln in s: self.d.text((x, y), ln, font=sf, fill=70); y += int(sf.size * 1.3)
        return y + self.px(20)
    def lead(self, kicker, it, lines=4):
        f = F("DejaVuSans-Bold.ttf", self.px(22)); self.d.text((self.m, self.y), kicker.upper(), font=f, fill=0); self.y += self.px(34)
        hf = F("DejaVuSerif-Bold.ttf", self.px(54)); bf = F("DejaVuSerif.ttf", self.px(27))
        for ln in self.wrap(it["title"], hf, self.W - 2 * self.m, 3): self.d.text((self.m, self.y), ln, font=hf, fill=0); self.y += self.px(64)
        for ln in self.wrap(it.get("summary", ""), bf, self.W - 2 * self.m, lines): self.d.text((self.m, self.y), ln, font=bf, fill=40); self.y += self.px(36)
        self.y += self.px(12); self.rule(self.y, 2); self.y += self.px(22)
    def columns(self, sections, per_section=4, top=None):
        """Flow sections into two columns; never leaves an empty header."""
        top = top or self.y
        gap = self.px(34); cw = (self.W - 2 * self.m - gap) // 2
        cols = [[self.m, top], [self.m + cw + gap, top]]
        self.d.line([(self.m + cw + gap // 2, top), (self.m + cw + gap // 2, self.bottom)], fill=0, width=1)
        tf, sf = F("DejaVuSerif-Bold.ttf", self.px(29)), F("DejaVuSerif.ttf", self.px(22))
        for sec in sections:
            items = [i for i in sec["items"] if i.get("title")][:per_section]
            if not items: continue
            need = self.px(48) + self.story_h(items[0], cw, tf, sf)[2]
            ci = 0 if cols[0][1] <= cols[1][1] else 1
            if cols[ci][1] + need > self.bottom:
                ci = 1 - ci
                if cols[ci][1] + need > self.bottom: continue
            x, y = cols[ci]
            y = self.section_bar(x, y, cw, sec["name"])
            for it in items:
                if y + self.story_h(it, cw, tf, sf)[2] > self.bottom: break
                y = self.story(x, y, cw, it, tf, sf)
            cols[ci][1] = y + self.px(12)
    def save(self, path):
        self.footer()
        img = self.img.rotate(self.cfg["rotate"], expand=True) if self.cfg.get("rotate") else self.img
        img.save(path)

def weather_box(p, x, y, w, wx, compact=False):
    d = p.d; big = F("DejaVuSerif-Bold.ttf", p.px(76)); f = F("DejaVuSans.ttf", p.px(22)); fb = F("DejaVuSans-Bold.ttf", p.px(22))
    y = p.section_bar(x, y, w, "Langley Weather")
    d.text((x, y), f"{wx['now']}°", font=big, fill=0)
    t0 = wx["days"][0]
    d.text((x + p.px(150), y + p.px(8)), wx["now_code"], font=fb, fill=0)
    d.text((x + p.px(150), y + p.px(38)), f"High {t0['hi']}° · Low {t0['lo']}° · {t0['pop']}% rain", font=f, fill=0)
    y += p.px(100)
    for dd in wx["days"][1:4]:
        day = datetime.date.fromisoformat(dd["date"]).strftime("%a")
        d.text((x, y), f"{day}", font=fb, fill=0)
        d.text((x + p.px(70), y), f"{dd['hi']}°/{dd['lo']}°  {dd['code']}  {dd['pop']}%", font=f, fill=0); y += p.px(32)
    return y + p.px(16)

def list_box(p, x, y, w, name, rows, empty="Nothing scheduled"):
    f = F("DejaVuSans.ttf", p.px(22)); fb = F("DejaVuSans-Bold.ttf", p.px(22))
    y = p.section_bar(x, y, w, name)
    if not rows: p.d.text((x, y), empty, font=f, fill=80); return y + p.px(44)
    for left, right in rows:
        p.d.text((x, y), left, font=fb, fill=0)
        for ln in p.wrap(right, f, w - p.px(140), 2):
            p.d.text((x + p.px(140), y), ln, font=f, fill=0); y += p.px(30)
        y += p.px(6)
    return y + p.px(14)

def countdowns(cfg, today):
    rows = []
    for c in cfg.get("countdowns", []):
        m, dday = map(int, c["date"][5:].split("-")) if len(c["date"]) == 10 else (None, None)
        if c.get("yearly"):
            target = datetime.date(today.year, m, dday)
            if target < today: target = datetime.date(today.year + 1, m, dday)
        else:
            target = datetime.date.fromisoformat(c["date"])
        n = (target - today).days
        if n < 0: continue
        rows.append((n, "Today!" if n == 0 else f"{n:,} days", c["name"]))
    return [(a, b) for _, a, b in sorted(rows)][:5]

# ---------------------------------------------------------------- pages
def build(cfg, data, outdir):
    tz = ZoneInfo(cfg["timezone"]); now = datetime.datetime.now(tz); today = now.date()
    os.makedirs(outdir, exist_ok=True)
    feeds = data["feeds"]

    # Page 1: front
    p = Page(cfg, now, 1, "Front Page")
    local = feeds.get("Langley & Fraser Valley", [])
    if local: p.lead("Langley & Fraser Valley", local[0])
    gap = p.px(34); cw = (p.W - 2 * p.m - gap) // 2; x2 = p.m + cw + gap
    top = p.y
    yl = weather_box(p, p.m, top, cw, data["weather"]) if data.get("weather") else top
    yr = list_box(p, x2, top, cw, "Countdowns", countdowns(cfg, today))
    if data.get("quote"):
        q = data["quote"]; qf = F("DejaVuSerif-Italic.ttf", p.px(28)); af = F("DejaVuSans.ttf", p.px(22))
        yr = p.section_bar(x2, yr, cw, "Quote of the Day")
        for ln in p.wrap(f"“{q['q']}”", qf, cw, 7): p.d.text((x2, yr), ln, font=qf, fill=0); yr += p.px(38)
        p.d.text((x2, yr + p.px(6)), f"— {q['a']}", font=af, fill=0); yr += p.px(50)
    p.d.line([(p.m + cw + gap // 2, top), (p.m + cw + gap // 2, max(yl, yr))], fill=0, width=1)
    rest = [{"name": "Vancouver & B.C.", "items": feeds.get("Vancouver & B.C.", [])[:2]}]
    p.columns(rest, 2, top=max(yl, yr) + p.px(10))
    p.save(f"{outdir}/page1.png")

    # Page 2: local
    p = Page(cfg, now, 2, "Local")
    bc = feeds.get("Vancouver & B.C.", [])
    lead_i = 2 if len(bc) > 2 else 0
    if bc: p.lead("Vancouver & B.C.", bc[lead_i], 3)
    p.columns([{"name": "Langley & Fraser Valley", "items": local[1:]}, {"name": "Around B.C.", "items": bc[3:] if lead_i else bc[1:]}], 5)
    p.save(f"{outdir}/page2.png")

    # Page 3: world, tech, markets
    p = Page(cfg, now, 3, "World · Tech · Markets")
    world = feeds.get("World", [])
    if world: p.lead("World", world[0], 3)
    if data.get("stocks"):
        f = F("DejaVuSans-Bold.ttf", p.px(26)); fs = F("DejaVuSans.ttf", p.px(26))
        p.y = p.section_bar(p.m, p.y, p.W - 2 * p.m, "Markets (CAD)")
        n = len(data["stocks"]); cell = (p.W - 2 * p.m) // max(n, 1)
        for i, s in enumerate(data["stocks"]):
            x = p.m + i * cell
            arrow = "▲" if s["chg"] >= 0 else "▼"
            p.d.text((x, p.y), s["label"], font=f, fill=0)
            unit = "" if s["label"].startswith("TSX") else "C$"
            p.d.text((x, p.y + p.px(34)), f"{unit}{s['price']:,.2f} {arrow}{abs(s['chg']):.1f}%", font=fs, fill=0)
        p.y += p.px(90)
    p.columns([{"name": "World", "items": world[1:]}, {"name": "Tech & Gadgets", "items": feeds.get("Tech & Gadgets", [])}], 5)
    p.save(f"{outdir}/page3.png")

    # Page 4: newsletters
    p = Page(cfg, now, 4, "From Your Inbox")
    nl = data.get("newsletters") or []
    if nl:
        p.columns(nl, 3)
    else:
        f = F("DejaVuSerif-Italic.ttf", p.px(30)); p.center("No newsletters in the last 30 hours.", f, p.y + p.px(200))
    p.save(f"{outdir}/page4.png")

    # Night: tomorrow's weather (the Kindle draws the live clock on top, in the top half)
    img = Image.new("L", (cfg["width"], cfg["height"]), 255); d = ImageDraw.Draw(img); s = cfg["width"] / 1264
    def c(t, f, y):
        d.text(((cfg["width"] - d.textlength(t, font=f)) / 2, y), t, font=f, fill=0)
    c(cfg["paper_name"].upper(), F("DejaVuSerif-Bold.ttf", 40 * s), 70 * s)
    if data.get("weather") and len(data["weather"]["days"]) > 1:
        t = data["weather"]["days"][1]
        c("TOMORROW", F("DejaVuSans-Bold.ttf", 34 * s), 900 * s)
        c(f"{t['hi']}° / {t['lo']}°", F("DejaVuSerif-Bold.ttf", 150 * s), 960 * s)
        c(f"{t['code']} · {t['pop']}% chance of rain", F("DejaVuSans.ttf", 40 * s), 1150 * s)
    c("The morning edition arrives at 6:00 AM", F("DejaVuSans.ttf", 28 * s), cfg["height"] - 120 * s)
    if cfg.get("rotate"): img = img.rotate(cfg["rotate"], expand=True)
    img.save(f"{outdir}/night.png")
    with open(f"{outdir}/edition.txt", "w") as fh: fh.write(now.strftime("%Y%m%d%H%M"))

def gather(cfg, sample=False):
    if sample: return json.load(open(cfg["sample_file"]))
    tz = ZoneInfo(cfg["timezone"]); today = datetime.datetime.now(tz).date(); H = cfg.get("max_age_hours", 30)
    data = {"feeds": {}}
    def safe(name, fn):
        try: return fn()
        except Exception as e: print(f"{name} failed: {e}", file=sys.stderr); return None
    for sec in cfg["feeds"]:
        items = []
        for url in sec["urls"]:
            items += safe(sec["name"], lambda: fetch_feed(url, 8, H)) or []
        data["feeds"][sec["name"]] = items
    data["weather"] = safe("weather", lambda: fetch_weather(cfg["weather"]))
    data["quote"] = safe("quote", fetch_quote)
    data["stocks"] = safe("stocks", lambda: fetch_stocks(cfg.get("stocks", [])))
    data["newsletters"] = safe("newsletters", lambda: fetch_newsletters(cfg["newsletters"], H)) or []
    return data

if __name__ == "__main__":
    cfg = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "config.json"))
    build(cfg, gather(cfg, "--sample" in sys.argv), cfg.get("output_dir", "out"))
