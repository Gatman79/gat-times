#!/usr/bin/env python3
"""The Morning Gat - a personal e-ink newspaper for a jailbroken Kindle.

Builds out/edition.tgz containing:
  pages/*.png   one image per screen (front, section pages, article pages)
  map.txt       tap regions:  <page> <x0> <y0> <x1> <y1> <target-page>
  order.txt     reading order (for "next page" taps)
  edition.txt   edition id
plus out/edition.txt (so the Kindle can check cheaply for a new edition).

Env (all optional): GMAIL_USER, GMAIL_APP_PASSWORD, ANTHROPIC_API_KEY
"""
import json, sys, os, re, html, datetime, imaplib, email, email.header, email.utils, tarfile, io, shutil
import urllib.request, urllib.parse, xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo
from PIL import Image, ImageDraw, ImageFont

CFG = json.load(open(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else "config.json"))
TZ = ZoneInfo(CFG["timezone"])
NOW = datetime.datetime.now(TZ)
W, H = CFG["width"], CFG["height"]
FONT_DIR = "/usr/share/fonts/truetype/dejavu/"
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"}
def F(name, size): return ImageFont.truetype(FONT_DIR + name, int(size))
def log(*a): print(*a, file=sys.stderr, flush=True)

def get(url, timeout=20):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()

def clean(t):
    t = re.sub(r"<[^>]+>", " ", html.unescape(t or ""))
    return re.sub(r"\s+", " ", t).strip()

# ============================================================ sources
def fetch_feed(url, limit, max_age_h):
    root = ET.fromstring(get(url))
    A = "{http://www.w3.org/2005/Atom}"
    items = root.findall(".//item") or root.findall(f".//{A}entry")
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=max_age_h)
    out = []
    for it in items:
        title = clean(it.findtext("title") or it.findtext(f"{A}title"))
        desc = clean(it.findtext("description") or it.findtext(f"{A}summary") or it.findtext(f"{A}content"))
        link = it.findtext("link") or ""
        if not link:
            le = it.find(f"{A}link"); link = le.get("href") if le is not None else ""
        date = it.findtext("pubDate") or it.findtext(f"{A}updated") or it.findtext(f"{A}published")
        try:
            d = email.utils.parsedate_to_datetime(date) if date and "," in date else datetime.datetime.fromisoformat(date.replace("Z", "+00:00"))
            if d.tzinfo is None: d = d.replace(tzinfo=datetime.timezone.utc)
            if d < cutoff: continue
        except Exception:
            pass
        source = ""
        if "bing.com" in link and "url=" in link:   # Bing News wraps the real article URL
            link = urllib.parse.parse_qs(urllib.parse.urlparse(link).query).get("url", [link])[0]
            src = [e.text for e in it if e.tag.endswith("Source") and e.text]
            source = src[0] if src else urllib.parse.urlparse(link).netloc.replace("www.", "")
        elif "news.google.com" in url:
            m = re.match(r"(.*) - ([^-]{2,40})$", title)
            if m: title, source = m.group(1), m.group(2)
            desc = ""
        elif not source:
            source = urllib.parse.urlparse(link).netloc.replace("www.", "")
        if title:
            out.append({"title": title, "dek": desc, "link": link.strip(), "source": source, "body": []})
        if len(out) >= limit: break
    return out

def resolve_google(link):
    if "news.google.com" not in link: return link
    try:
        from googlenewsdecoder import gnewsdecoder
        r = gnewsdecoder(link, interval=0)
        if r.get("status"): return r["decoded_url"]
    except Exception as e:
        log("gnews decode failed", e)
    return link

ART_JUNK = re.compile(r"(cookies?\b|we use cookies|your browser|enable javascript|sign up for (our|the)|subscribe (now|today|to our)|newsletter sign|all rights reserved|click here|advertisement$|^share this|^follow us)", re.I)

def extract_article(story):
    """Fill story['body'] (list of paragraphs) with the article's full text, if the site allows it."""
    try:
        import trafilatura
        url = resolve_google(story["link"]); story["link"] = url
        if "news.google.com" in url: return story
        downloaded = trafilatura.fetch_url(url)
        text = trafilatura.extract(downloaded, include_comments=False, include_tables=False, favor_precision=True) if downloaded else None
        if text:
            paras = [p.strip() for p in text.split("\n") if len(p.strip()) > 1 and not ART_JUNK.search(p)]
            if sum(len(p) for p in paras) > 400:
                story["body"] = paras[:80]
                if not story["dek"]: story["dek"] = paras[0][:300]
    except Exception as e:
        log("extract failed", story["link"][:80], e)
    return story

WMO = {0:"Clear",1:"Mostly clear",2:"Partly cloudy",3:"Overcast",45:"Fog",48:"Fog",51:"Light drizzle",53:"Drizzle",55:"Heavy drizzle",
       61:"Light rain",63:"Rain",65:"Heavy rain",66:"Freezing rain",67:"Freezing rain",71:"Light snow",73:"Snow",75:"Heavy snow",77:"Snow grains",
       80:"Showers",81:"Showers",82:"Heavy showers",85:"Snow showers",86:"Snow showers",95:"Thunderstorms",96:"Thunderstorms",99:"Thunderstorms"}
def fetch_weather():
    c = CFG["weather"]
    j = json.loads(get(f"https://api.open-meteo.com/v1/forecast?latitude={c['lat']}&longitude={c['lon']}"
        "&current=temperature_2m,weather_code&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"
        f"&timezone={CFG['timezone']}&forecast_days=4"))
    dd = j["daily"]
    days = [{"date": dd["time"][i], "code": WMO.get(dd["weather_code"][i], ""), "hi": round(dd["temperature_2m_max"][i]),
             "lo": round(dd["temperature_2m_min"][i]), "pop": dd["precipitation_probability_max"][i]} for i in range(len(dd["time"]))]
    return {"now": round(j["current"]["temperature_2m"]), "now_code": WMO.get(j["current"]["weather_code"], ""), "days": days}

def fetch_quote():
    j = json.loads(get("https://zenquotes.io/api/today")); return {"q": j[0]["q"], "a": j[0]["a"]}

GOOGLE_SYM = {"L.TO": "L:TSE", "^GSPTSE": "OSPTX:INDEXTSI", "USDCAD=X": "USD-CAD"}
def _yahoo(sym):
    for host in ("query2", "query1"):
        try:
            j = json.loads(get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=5d&interval=1d"))
            r = j["chart"]["result"][0]
            closes = [x for x in r["indicators"]["quote"][0]["close"] if x is not None]
            last = r["meta"].get("regularMarketPrice", closes[-1])
            prev = r["meta"].get("chartPreviousClose") if len(closes) < 2 else closes[-2]
            return last, prev
        except Exception as e: err = e
    raise err
def _google(sym):
    t = get(f"https://www.google.com/finance/quote/{GOOGLE_SYM.get(sym, sym)}?hl=en").decode("utf-8", "replace")
    last = float(re.search(r'data-last-price="([0-9.]+)"', t).group(1))
    m = re.search(r"Previous close.{0,400}?>\$?([0-9,]+\.[0-9]+)<", t, re.S)
    return last, float(m.group(1).replace(",", "")) if m else last
def _boc_usdcad():
    j = json.loads(get("https://www.bankofcanada.ca/valet/observations/FXUSDCAD/json?recent=2"))
    v = [float(o["FXUSDCAD"]["v"]) for o in j["observations"]]
    return v[-1], v[-2] if len(v) > 1 else v[-1]
def fetch_stocks():
    out = []
    for label, sym in CFG.get("stocks", []):
        tries = [_yahoo, _google] + ([_boc_usdcad] if sym == "USDCAD=X" else [])
        for fn in tries:
            try:
                last, prev = fn(sym) if fn is not _boc_usdcad else fn()
                out.append({"label": label, "price": last, "chg": (last - prev) / prev * 100 if prev else 0}); break
            except Exception as e: log(f"stock {sym} via {fn.__name__} failed: {e}")
    if not out: raise RuntimeError("no stock source worked")
    return out

# --- newsletters (Gmail over IMAP, read-only)
def _text_of(msg):
    plain, htm = "", ""
    for part in msg.walk():
        ct = part.get_content_type()
        if ct not in ("text/plain", "text/html") or str(part.get("Content-Disposition", "")).startswith("attachment"): continue
        body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        if ct == "text/plain" and not plain: plain = body
        if ct == "text/html" and not htm: htm = body
    if htm:   # html usually has cleaner paragraphs than the plain part
        h = re.sub(r"(?is)<(style|script|head).*?</\1>", " ", htm)
        h = re.sub(r"(?i)<br\s*/?>|</(p|div|h[1-6]|li|tr)>", "\n", h)
        return html.unescape(re.sub(r"<[^>]+>", " ", h))
    return html.unescape(plain)

JUNK = re.compile(r"(view in browser|read online|unsubscribe|sponsored|advertise|together with|presented by|forwarded|sign up|manage (your )?preferences|privacy policy|^https?://|\bupgrade\b|refer a friend|^\W+$|\| ?$)", re.I)
def _paras(text):
    out = []
    for p in text.split("\n"):
        p = re.sub(r"[\u034f\u200c\u200b\u00ad\xa0]+", " ", p); p = re.sub(r"\(?https?://\S+\)?", "", p)
        p = re.sub(r"\s+", " ", p).replace("**", "").replace("__", "").strip()
        if len(p) > 40 and not JUNK.search(p): out.append(p)
    return out[:60]

def fetch_newsletters():
    user = (os.environ.get("GMAIL_USER") or "").strip(); pw = re.sub(r"\s+", "", os.environ.get("GMAIL_APP_PASSWORD") or "")
    if not (user and pw): log("no Gmail credentials"); return {}
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=CFG["max_age_hours"])
    M = imaplib.IMAP4_SSL("imap.gmail.com"); M.login(user, pw); M.select('"[Gmail]/All Mail"', readonly=True)
    out = {}
    for sec, senders in CFG["newsletters"].items():
        for sender in senders:
            _, data = M.search(None, "FROM", f'"{sender}"', "SINCE", (since - datetime.timedelta(days=1)).strftime("%d-%b-%Y"))
            for num in reversed(data[0].split()[-3:]):
                _, raw = M.fetch(num, "(BODY.PEEK[])")
                msg = email.message_from_bytes(raw[0][1])
                try:
                    if email.utils.parsedate_to_datetime(msg["Date"]) < since: continue
                except Exception: pass
                subj = str(email.header.make_header(email.header.decode_header(msg["Subject"] or "")))
                subj = re.sub(r"^[^\w\"'$]+", "", subj).strip()
                name = email.utils.parseaddr(str(email.header.make_header(email.header.decode_header(msg["From"] or ""))))[0]
                name = re.sub(r"=\?[^?]+\?[bBqQ]\?[^?]*\?=", "", name).strip(" -\u2013") or sender
                body = _paras(_text_of(msg))
                out.setdefault(sec, []).append({"title": subj, "dek": body[0][:300] if body else "", "link": "", "source": name, "body": body})
    M.logout()
    return out

# ============================================================ AI editor (budget-capped)
def usage_path(): return "usage.json"
def load_usage():
    try: u = json.load(open(usage_path()))
    except Exception: u = {}
    month = NOW.strftime("%Y-%m")
    if u.get("month") != month: u = {"month": month, "usd": 0.0, "runs": 0}
    return u

def ai_editor(sections, newsletters, weather):
    key = os.environ.get("ANTHROPIC_API_KEY")
    ai = CFG["ai"]
    if not key: log("no ANTHROPIC_API_KEY; skipping editor"); return None
    u = load_usage()
    if u["usd"] >= ai["monthly_cap_usd"]:
        log(f"AI budget reached ({u['usd']:.3f} USD this month); skipping editor"); return None
    if NOW.strftime("%H") not in ai.get("run_hours", ["05", "11", "17"]):
        pass
    # compact list of candidate stories
    cands, n = [], 0
    for sec in sections:
        for s in sec["stories"]:
            s["id"] = f"s{n}"; n += 1
            txt = " ".join(s["body"])[:ai["chars_per_story"]] if s["body"] else s["dek"][:300]
            cands.append(f'[{s["id"]}] ({sec["name"]}) {s["title"]} -- {s["source"]}\n{txt}')
    for name, items in newsletters.items():
        for s in items:
            s["id"] = f"s{n}"; n += 1
            cands.append(f'[{s["id"]}] (Newsletter: {name}) {s["title"]} -- {s["source"]}\n{" ".join(s["body"])[:ai["chars_per_story"]]}')
    wx = f'{weather["now"]}C {weather["now_code"]}, high {weather["days"][0]["hi"]}C' if weather else "unknown"
    prompt = f"""You are the editor of "{CFG['paper_name']}", a one-reader morning newspaper for {CFG['reader']['about']}
Today is {NOW.strftime('%A, %B %-d, %Y')}. Weather in Langley: {wx}.
Reader's interests, most important first: {', '.join(CFG['reader']['interests'])}.

Below are today's candidate stories (id, section, headline, source, text). Return ONLY JSON:
{{"brief": [3-5 short bullet strings: what this reader should know today, specific and concrete, each under 30 words],
  "greeting": "one warm, witty line (max 20 words) to open the paper",
  "picks": [the 6-10 story ids most worth his time, best first],
  "summaries": {{"<id>": "2-3 sentence plain summary of why it matters, for EVERY id in picks and every newsletter id"}}}}
Never invent facts not in the text.

STORIES:
""" + "\n\n".join(cands)
    prompt = prompt[: ai["max_prompt_chars"]]
    body = json.dumps({"model": ai["model"], "max_tokens": ai["max_output_tokens"], "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        r = json.loads(urllib.request.urlopen(req, timeout=120).read())
    except Exception as e:
        log("AI editor failed:", e); return None
    usage = r.get("usage", {})
    cost = usage.get("input_tokens", 0) / 1e6 * ai["usd_per_mtok_in"] + usage.get("output_tokens", 0) / 1e6 * ai["usd_per_mtok_out"]
    u["usd"] = round(u["usd"] + cost, 5); u["runs"] += 1
    json.dump(u, open(usage_path(), "w"))
    log(f"AI editor: {usage} cost ${cost:.4f}; month to date ${u['usd']:.3f}")
    text = "".join(c.get("text", "") for c in r.get("content", []))
    m = re.search(r"\{.*\}", text, re.S)
    try: return json.loads(m.group(0)) if m else None
    except Exception as e: log("AI JSON parse failed", e); return None

# ============================================================ rendering
class Book:
    """Collects pages, tap regions and reading order."""
    def __init__(self): self.pages, self.map, self.order = {}, [], []
    def add(self, pid, img, in_order=True):
        self.pages[pid] = img
        if in_order: self.order.append(pid)
    def tap(self, pid, box, target): self.map.append((pid, *[int(v) for v in box], target))

def new_page(title, kicker=None):
    img = Image.new("L", (W, H), 255); d = ImageDraw.Draw(img); m = 48
    f = F("DejaVuSerif-Bold.ttf", 50); d.text((m, m - 4), CFG["paper_name"], font=f, fill=0)
    sf = F("DejaVuSans-Bold.ttf", 24); lab = title.upper()
    d.text((W - m - d.textlength(lab, font=sf), m + 18), lab, font=sf, fill=0)
    d.line([(m, m + 66), (W - m, m + 66)], fill=0, width=5)
    hf = F("DejaVuSans.ttf", 20); hint = "‹ BACK" ; d.text((m, H - 52), hint, font=hf, fill=0)
    home = "⌂ FRONT PAGE"; d.text(((W - d.textlength(home, font=hf)) / 2, H - 52), home, font=hf, fill=0)
    nx = "NEXT ›"; d.text((W - m - d.textlength(nx, font=hf), H - 52), nx, font=hf, fill=0)
    d.line([(m, H - 62), (W - m, H - 62)], fill=0, width=1)
    return img, d, m + 90

def wrap(d, text, f, width, max_lines=99):
    words, lines, cur = (text or "").split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if d.textlength(t, font=f) <= width: cur = t
        else:
            if cur: lines.append(cur)
            cur = w
            if len(lines) == max_lines: break
    if cur and len(lines) < max_lines: lines.append(cur)
    if lines and len(lines) == max_lines and " ".join(lines) != " ".join(words):
        last = lines[-1]
        while last and d.textlength(last + "…", font=f) > width: last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines

def render_article(book, story, section_name, back_to):
    """Paginate one story into as many screens as needed. Returns first page id."""
    sid = story["pid"]; m = 48; width = W - 2 * m
    tf, bf, sf, kf = F("DejaVuSerif-Bold.ttf", 46), F("DejaVuSerif.ttf", 29), F("DejaVuSerif-Italic.ttf", 27), F("DejaVuSans-Bold.ttf", 22)
    blocks = []
    blocks.append(("kicker", f"{section_name.upper()}  ·  {story['source']}"))
    blocks.append(("title", story["title"]))
    if story.get("summary"): blocks.append(("summary", story["summary"]))
    paras = story["body"] or ([story["dek"]] if story["dek"] else [])
    if not story["body"]:
        paras = paras + [f"(The full story is behind {story['source'] or 'the publisher'}'s website and couldn't be printed.)"]
    for p in paras: blocks.append(("para", p))
    pages, img, d, y = [], *new_page(section_name)
    bottom = H - 80
    def flush():
        nonlocal img, d, y
        pages.append(img); img, d, y = new_page(section_name)
    for kind, text in blocks:
        f, lh, gap, fill = {"kicker": (kf, 32, 6, 0), "title": (tf, 56, 14, 0), "summary": (sf, 38, 18, 30), "para": (bf, 41, 16, 0)}[kind]
        for ln in wrap(d, text, f, width):
            if y + lh > bottom: flush()
            d.text((m, y), ln, font=f, fill=fill); y += lh
        y += gap
        if kind == "summary":
            d.line([(m, y), (m + 200, y)], fill=0, width=2); y += 22
    pages.append(img)
    ids = []
    for i, im in enumerate(pages):
        pid = sid if i == 0 else f"{sid}_{i + 1}"
        if len(pages) > 1:
            dd = ImageDraw.Draw(im); pf = F("DejaVuSans.ttf", 20); t = f"{i + 1} / {len(pages)}"
            dd.text(((W - dd.textlength(t, font=pf)) / 2, H - 92), t, font=pf, fill=80)
        book.add(pid, im); ids.append(pid)
        book.tap(pid, (0, 0, W, 130), "front"); book.tap(pid, (0, H - 90, W // 3, H), back_to)
        book.tap(pid, (W // 3, H - 90, 2 * W // 3, H), "front")
        book.tap(pid, (0, 130, W // 4, H - 70), ids[i - 1] if i else back_to)
    for i, pid in enumerate(ids):   # next-page zone: right side of screen
        nxt = ids[i + 1] if i + 1 < len(ids) else back_to
        book.tap(pid, (W // 4, 130, W, H), nxt)
    return ids[0]

def render_section(book, sec, n_sec):
    """A section index page: tap any story to open it."""
    m = 48; width = W - 2 * m
    img, d, y = new_page(sec["name"])
    pid = f"sec{n_sec}"
    tf, df, sf = F("DejaVuSerif-Bold.ttf", 34), F("DejaVuSerif.ttf", 24), F("DejaVuSans.ttf", 19)
    regions = []
    for s in sec["stories"]:
        t = wrap(d, s["title"], tf, width, 3); dek = wrap(d, s.get("summary") or s["dek"], df, width, 3)
        need = len(t) * 42 + len(dek) * 32 + 56
        if y + need > H - 80: break
        y0 = y
        for ln in t: d.text((m, y), ln, font=tf, fill=0); y += 42
        for ln in dek: d.text((m, y), ln, font=df, fill=60); y += 32
        tag = f"{s['source']}  ·  {'Tap to read' if s['body'] else 'Headline only'}"
        d.text((m, y + 4), tag, font=sf, fill=90); y += 34
        d.line([(m, y + 6), (W - m, y + 6)], fill=170, width=1); y += 22
        regions.append(((0, y0 - 8, W, y), s))
    book.add(pid, img)
    book.tap(pid, (0, 0, W, 130), "front")
    for box, s in regions:
        s["pid"] = f"a{s['id_num']}"
        book.tap(pid, box, s["pid"])
    book.tap(pid, (0, H - 90, 2 * W // 3, H), "front")
    return pid, [s for _, s in regions]

def render_front(book, sections, nl_sections, edit, weather, quote, stocks):
    img = Image.new("L", (W, H), 255); d = ImageDraw.Draw(img); m = 48; width = W - 2 * m
    f = F("DejaVuSerif-Bold.ttf", 112); t = CFG["paper_name"]
    d.text(((W - d.textlength(t, font=f)) / 2, m - 14), t, font=f, fill=0)
    y = m + 122; d.line([(m, y), (W - m, y)], fill=0, width=5)
    mf = F("DejaVuSerif.ttf", 23); left = NOW.strftime("%A, %B %-d, %Y").upper(); right = CFG["tagline"]
    d.text((m, y + 9), left, font=mf, fill=0); d.text((W - m - d.textlength(right, font=mf), y + 9), right, font=mf, fill=0)
    y += 44; d.line([(m, y), (W - m, y)], fill=0, width=2); y += 20

    # greeting + brief
    if edit and edit.get("greeting"):
        gf = F("DejaVuSerif-Italic.ttf", 28)
        for ln in wrap(d, edit["greeting"], gf, width, 2): d.text((m, y), ln, font=gf, fill=0); y += 36
        y += 8
    if edit and edit.get("brief"):
        d.rectangle([m, y, W - m, y + 38], fill=0); d.text((m + 12, y + 5), "YOUR MORNING BRIEF", font=F("DejaVuSans-Bold.ttf", 24), fill=255); y += 52
        bf = F("DejaVuSerif.ttf", 25)
        for b in edit["brief"][:5]:
            lines = wrap(d, b, bf, width - 30, 3)
            d.text((m, y), "•", font=bf, fill=0)
            for ln in lines: d.text((m + 30, y), ln, font=bf, fill=0); y += 33
            y += 8
        y += 8

    # weather + markets strip
    if weather:
        sf, sb = F("DejaVuSans.ttf", 22), F("DejaVuSans-Bold.ttf", 22)
        t0 = weather["days"][0]
        line = f"LANGLEY  {weather['now']}°  {weather['now_code']} · High {t0['hi']}° Low {t0['lo']}° · {t0['pop']}% rain"
        d.text((m, y), line, font=sb, fill=0); y += 30
        nxt = "   ".join(f"{datetime.date.fromisoformat(x['date']).strftime('%a')} {x['hi']}°/{x['lo']}° {x['code']}" for x in weather["days"][1:4])
        d.text((m, y), nxt, font=sf, fill=60); y += 30
    if stocks:
        sf = F("DejaVuSans.ttf", 22)
        parts = []
        for s in stocks:
            unit = "" if s["label"].startswith("TSX") else "C$"
            parts.append(f"{s['label']} {unit}{s['price']:,.2f} {'▲' if s['chg'] >= 0 else '▼'}{abs(s['chg']):.1f}%")
        d.text((m, y), "   ".join(parts), font=sf, fill=0); y += 30
    d.line([(m, y + 6), (W - m, y + 6)], fill=0, width=2); y += 22

    # top stories (editor's picks, else first of each section)
    by_id = {s["id"]: s for sec in sections for s in sec["stories"]}
    by_id.update({s["id"]: s for items in nl_sections.values() for s in items})
    picks = [by_id[i] for i in (edit or {}).get("picks", []) if i in by_id and by_id[i].get("pid")]
    if not picks:
        picks = [sec["stories"][0] for sec in sections if sec["stories"] and sec["stories"][0].get("pid")]
    tf, df = F("DejaVuSerif-Bold.ttf", 31), F("DejaVuSerif.ttf", 23)
    d.text((m, y), "TOP STORIES — tap to read", font=F("DejaVuSans-Bold.ttf", 22), fill=0); y += 36
    bottom = H - 210
    for s in picks:
        tl = wrap(d, s["title"], tf, width, 2); dl = wrap(d, s.get("summary") or s["dek"], df, width, 2)
        need = len(tl) * 38 + len(dl) * 29 + 22
        if y + need > bottom: break
        y0 = y
        for ln in tl: d.text((m, y), ln, font=tf, fill=0); y += 38
        for ln in dl: d.text((m, y), ln, font=df, fill=60); y += 29
        y += 16; book.tap("front", (0, y0 - 6, W, y), s["pid"])

    # section buttons
    secs = [(sec["name"], sec["pid"]) for sec in sections if sec.get("pid")]
    if nl_sections: secs.append(("From Your Inbox", "inbox"))
    bf = F("DejaVuSans-Bold.ttf", 21); cols = 3; bw = (width - (cols - 1) * 14) // cols; bh = 56
    y = H - 70 - 2 * (bh + 12)
    for i, (name, target) in enumerate(secs[:6]):
        x = m + (i % cols) * (bw + 14); yy = y + (i // cols) * (bh + 12)
        d.rectangle([x, yy, x + bw, yy + bh], outline=0, width=3)
        lab = name.upper()
        while d.textlength(lab, font=bf) > bw - 20: lab = lab[:-1]
        d.text((x + (bw - d.textlength(lab, font=bf)) / 2, yy + 15), lab, font=bf, fill=0)
        book.tap("front", (x, yy, x + bw, yy + bh), target)
    xf = F("DejaVuSans-Bold.ttf", 22); xl = "✕ CLOSE PAPER"
    d.rectangle([m, H - 58, m + d.textlength(xl, font=xf) + 30, H - 14], outline=0, width=2)
    d.text((m + 15, H - 50), xl, font=xf, fill=0)
    book.map.insert(0, ("front", 0, H - 64, W // 3, H, "exit"))
    hf = F("DejaVuSans.ttf", 18); hint = f"Printed {NOW.strftime('%-I:%M %p')} · power button = sleep"
    d.text((W - m - d.textlength(hint, font=hf), H - 46), hint, font=hf, fill=80)
    book.add("front", img)
    book.order.insert(0, book.order.pop())   # front is first in reading order

def render_night(weather):
    img = Image.new("L", (W, H), 255); d = ImageDraw.Draw(img)
    def c(t, f, y): d.text(((W - d.textlength(t, font=f)) / 2, y), t, font=f, fill=0)
    c(CFG["paper_name"].upper(), F("DejaVuSerif-Bold.ttf", 40), 70)
    if weather and len(weather["days"]) > 1:
        t = weather["days"][1]
        c("TOMORROW", F("DejaVuSans-Bold.ttf", 34), 900)
        c(f"{t['hi']}° / {t['lo']}°", F("DejaVuSerif-Bold.ttf", 150), 960)
        c(f"{t['code']} · {t['pop']}% chance of rain", F("DejaVuSans.ttf", 40), 1150)
    c("Tap to read today's paper", F("DejaVuSans.ttf", 28), H - 120)
    return img

# ============================================================ main
def main():
    sample = "--sample" in sys.argv
    H_age = CFG["max_age_hours"]
    def safe(name, fn, default=None):
        try: return fn()
        except Exception as e: log(f"{name} failed: {e}"); return default
    if sample:
        data = json.load(open("sample_data.json"))
        sections, nls, weather, quote, stocks = data["sections"], data["newsletters"], data["weather"], data.get("quote"), data.get("stocks")
    else:
        sections = []
        for sec in CFG["sections"]:
            stories, seen = [], set()
            for url in sec["feeds"]:
                for s in safe(sec["name"], lambda: fetch_feed(url, 8, H_age), []):
                    k = s["title"].lower()[:50]
                    if k not in seen: seen.add(k); stories.append(s)
            sections.append({"name": sec["name"], "stories": stories[: sec.get("max", 6)]})
        all_stories = [s for sec in sections for s in sec["stories"]]
        with ThreadPoolExecutor(8) as ex: list(ex.map(extract_article, all_stories))
        nls = safe("newsletters", fetch_newsletters, {})
        weather = safe("weather", fetch_weather); quote = safe("quote", fetch_quote); stocks = safe("stocks", fetch_stocks)

    # newsletters that belong to a section (e.g. AI, travel) join that section
    for sec in sections:
        for nl_name in [n for n in list(nls) if CFG.get("newsletter_into", {}).get(n) == sec["name"]]:
            sec["stories"] = nls.pop(nl_name) + sec["stories"]
    edit = None if sample else ai_editor(sections, nls, weather)
    if sample: edit = data.get("edit")
    summaries = (edit or {}).get("summaries", {})
    n = 0
    for s in [s for sec in sections for s in sec["stories"]] + [s for v in nls.values() for s in v]:
        s.setdefault("id", f"s{n}"); s["id_num"] = n; n += 1
        if s["id"] in summaries: s["summary"] = summaries[s["id"]]

    book = Book()
    for i, sec in enumerate(sections):
        if not sec["stories"]: continue
        pid, shown = render_section(book, sec, i); sec["pid"] = pid
        for s in shown: render_article(book, s, sec["name"], pid)
    if nls:
        inbox = {"name": "From Your Inbox", "stories": [s for v in nls.values() for s in v]}
        pid, shown = render_section(book, inbox, "x"); book.pages["inbox"] = book.pages.pop(pid)
        book.order[book.order.index(pid)] = "inbox"; book.map = [(("inbox" if p == pid else p), *rest) for p, *rest in book.map]
        for s in shown: render_article(book, s, "From Your Inbox", "inbox")
    render_front(book, sections, nls, edit, weather, quote, stocks)
    book.add("night", render_night(weather), in_order=False)

    edition = NOW.strftime("%Y%m%d%H%M")
    os.makedirs("out", exist_ok=True)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def addbytes(name, b):
            ti = tarfile.TarInfo(name); ti.size = len(b); ti.mtime = int(NOW.timestamp()); tar.addfile(ti, io.BytesIO(b))
        for pid, im in book.pages.items():
            b = io.BytesIO(); im.save(b, "PNG", optimize=False); addbytes(f"pages/{pid}.png", b.getvalue())
        addbytes("map.txt", "\n".join(" ".join(map(str, r)) for r in book.map).encode() + b"\n")
        addbytes("order.txt", "\n".join(book.order).encode() + b"\n")
        addbytes("edition.txt", edition.encode())
    open("out/edition.tgz", "wb").write(buf.getvalue())
    open("out/edition.txt", "w").write(edition)
    if "--preview" in sys.argv or sample:
        shutil.rmtree("preview", ignore_errors=True); os.makedirs("preview")
        for pid, im in book.pages.items(): im.save(f"preview/{pid}.png")
    log(f"edition {edition}: {len(book.pages)} pages, {len(buf.getvalue())//1024} KB")

if __name__ == "__main__":
    main()
