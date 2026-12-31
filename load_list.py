"""Reads the links in requests/*.json and writes the places it finds to results/<same name>.
Finds places from Google My Maps, KML/KMZ/GPX/GeoJSON files, tables and lists with coordinates,
page data and map links. A page that only names places has those names looked up on OpenStreetMap."""
import html, io, json, os, re, sys, time, urllib.parse, urllib.request, zipfile
import xml.etree.ElementTree as ET

UA = 'outer-world-day-trips/1.0 (+https://github.com/trina-duchess/outer-world)'
BOX = (40.5, 47.7, -124.9, -116.8)
MAX_BYTES, MAX_LOOKUPS = 15_000_000, 45


def get(url):
    if not re.match(r'https?://', url): raise ValueError('Only web links work')
    r = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': '*/*', 'Accept-Language': 'en'}), timeout=40)
    return r.read(MAX_BYTES), r.headers.get('Content-Type', '')


def text(s):
    s = re.sub(r'(?is)<(script|style|sup|noscript)\b.*?</\1>', ' ', s or '')
    s = html.unescape(re.sub(r'(?s)<[^>]+>', ' ', s))
    return re.sub(r'\s+', ' ', re.sub(r'\[\s*(\d+|[a-z]|edit)\s*\]', ' ', s)).strip()


def place(name, lat, lng, note='', source='', check=False):
    try: lat, lng = float(lat), float(lng)
    except (TypeError, ValueError): return None
    name = text(name)[:80]
    if not name or not re.search(r'[A-Za-z]{2}', name): return None
    p = dict(name=name, lat=round(lat, 5), lng=round(lng, 5), note=text(note)[:260], source=source)
    if check: p['check'] = True
    return p


def inside(p): return BOX[0] < p['lat'] < BOX[1] and BOX[2] < p['lng'] < BOX[3]


def from_xml(raw, src):
    root = ET.fromstring(raw); tag = lambda e: e.tag.rsplit('}', 1)[-1]; out = []
    for e in root.iter():
        if tag(e) == 'Placemark':
            d = {}; pt = None
            for c in e.iter():
                if tag(c) in ('name', 'description') and tag(c) not in d: d[tag(c)] = c.text or ''
                if tag(c) == 'Point': pt = next((x.text for x in c.iter() if tag(x) == 'coordinates'), None)
            if pt:
                a = pt.strip().split(','); out.append(place(d.get('name'), a[1], a[0], d.get('description', ''), src))
        elif tag(e) == 'wpt':
            d = {tag(c): c.text or '' for c in e}; out.append(place(d.get('name'), e.get('lat'), e.get('lon'), d.get('desc', ''), src))
    return out


def from_geojson(j, src):
    out = []
    for f in j.get('features', []):
        g, p = f.get('geometry') or {}, f.get('properties') or {}
        if g.get('type') == 'Point': out.append(place(p.get('name') or p.get('Name') or p.get('title'), g['coordinates'][1], g['coordinates'][0], p.get('description') or '', src))
    return out


DEC = re.compile(r'(\d{2}\.\d{2,})\s*°?\s*N?\s*[,;/|\s]\s*([-−–]?)\s*(1[12]\d\.\d{2,})\s*°?\s*W?')
DMS = re.compile(r'(\d{2})°\s*(\d{1,2})[′\'’]\s*(?:([\d.]+)[″"”]\s*)?N[\s,/]*(\d{3})°\s*(\d{1,2})[′\'’]\s*(?:([\d.]+)[″"”]\s*)?W')


def coords(s):
    m = DEC.search(s)
    if m: return float(m[1]), -float(m[3])
    m = DMS.search(s)
    if m: return int(m[1]) + int(m[2]) / 60 + float(m[3] or 0) / 3600, -(int(m[4]) + int(m[5]) / 60 + float(m[6] or 0) / 3600)


def from_rows(h, src):
    out = []
    for row in re.findall(r'(?is)<tr\b.*?</tr>', h):
        c = coords(text(row))
        if not c: continue
        cells = [text(x) for x in re.findall(r'(?is)<t[dh]\b[^>]*>(.*?)</t[dh]>', row)]
        name = next((x for x in cells if re.search(r'[A-Za-z]{3}', x) and len(x) < 80 and not coords(x)), '')
        out.append(place(name, *c, '', src))
    if out: return out
    for li in re.findall(r'(?is)<li\b[^>]*>(.*?)</li>', h):
        t = text(li); c = coords(t)
        if c: out.append(place(re.split(r'\s[-–—:(]|\d{2}[.°]', t)[0], *c, '', src))
    return out


def from_page_data(h, src):
    out = []
    def walk(x):
        if isinstance(x, list): [walk(y) for y in x]
        elif isinstance(x, dict):
            g = x.get('geo')
            if isinstance(g, dict) and g.get('latitude') and isinstance(x.get('name'), str): out.append(place(x['name'], g['latitude'], g['longitude'], x.get('description') if isinstance(x.get('description'), str) else '', src))
            [walk(y) for y in x.values()]
    for s in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', h):
        try: walk(json.loads(s))
        except ValueError: pass
    for a, t in re.findall(r'(?is)<a\b[^>]*href="([^"]*(?:google\.[a-z.]+/maps|maps\.google)[^"]*)"[^>]*>(.*?)</a>', h):
        u = urllib.parse.unquote(html.unescape(a)); m = re.search(r'!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)', u) or re.search(r'[@=/](4\d\.\d+),\s*(-1[12]\d\.\d+)', u); n = re.search(r'/place/([^/@]+)', u)
        if m: out.append(place(n[1].replace('+', ' ') if n else t, m[1], m[2], '', src))
    return out


SKIP = re.compile(r'(?i)\?|^(how|why|what|where|when|who|best|top|tips?|faq|about|related|share|comments?|more|map|getting|before|final|conclusion|contents|references|see also|external|notes|photo|subscribe|newsletter|leave|search|menu|navigation|categories|recent|follow|contact|popular|read|the best|things to|plan|overview|introduction|summary|resources|further|you may|also)\b')
COMMON = set('the of at and in on park state falls bridge covered winery vineyard vineyards trail lake creek river area scenic natural oregon farm museum garden gardens beach mountain mount hot springs'.split())


def names(h):
    body = re.sub(r'(?is)<(nav|header|footer|aside|form)\b.*?</\1>', ' ', h); seen = []
    for level in (r'h2', r'h3', r'h4', r'strong'):
        got = []
        for x in re.findall(rf'(?is)<{level}\b[^>]*>(.*?)</{level}>', body):
            t = re.sub(r'^\W*#?\d{1,3}\s*[.):–-]\s*', '', text(x)); t = re.split(r'\s[–—|]\s|\s-\s|:\s', t)[0].strip(' .')
            if 3 < len(t) < 70 and not SKIP.search(t) and len(t.split()) < 10 and t not in got: got.append(t)
        if len(got) > len(seen) * 1.5: seen = got
    return seen


NOTFOUND = []
TOWN = {'city', 'town', 'village', 'hamlet', 'county', 'state', 'suburb', 'postcode', 'road', 'municipality', 'locality', 'neighbourhood'}


def lookup(ns, src):
    out = []
    for n in ns[:MAX_LOOKUPS]:
        q = urllib.parse.urlencode(dict(q=n if re.search(r'(?i)oregon|washington', n) else n + ', Oregon', format='jsonv2', limit=1, viewbox=f'{BOX[2]},{BOX[1]},{BOX[3]},{BOX[0]}', bounded=1))
        try: r = json.loads(get('https://nominatim.openstreetmap.org/search?' + q)[0])
        except Exception as e: print('lookup', n, e); r = []
        time.sleep(1.1)
        if not r or r[0].get('addresstype') in TOWN: NOTFOUND.append(n); continue
        words = {w for w in re.findall(r'[a-z]{3,}', n.lower())} - COMMON; hit = set(re.findall(r'[a-z]{3,}', r[0].get('display_name', '').split(',')[0].lower()))
        if words and not words & hit: NOTFOUND.append(n); continue
        out.append(place(n, r[0]['lat'], r[0]['lon'], '', src, True))
    return out


def read(url, depth=0):
    m = re.search(r'google\.[a-z.]+/maps/d/.*?[?&]mid=([\w-]+)', html.unescape(url))
    if m:
        raw, _ = get('https://www.google.com/maps/d/kml?forcekml=1&mid=' + m[1]); return from_xml(raw, url)
    raw, kind = get(url)
    if raw[:2] == b'PK':
        z = zipfile.ZipFile(io.BytesIO(raw)); return from_xml(z.read(next(n for n in z.namelist() if n.lower().endswith('.kml'))), url)
    head = raw[:600].lstrip().lower()
    if b'<kml' in head or b'<gpx' in head: return from_xml(raw, url)
    if head[:1] in (b'{', b'['):
        j = json.loads(raw); return from_geojson(j if isinstance(j, dict) else {'features': j}, url)
    c = re.search(r'charset=([\w-]+)', kind); h = raw.decode(c[1] if c else 'utf-8', 'replace')
    out = [p for p in from_rows(h, url) if p]
    if len(out) > 2: return out
    if depth == 0:
        mids = list(dict.fromkeys(re.findall(r'google\.[a-z.]+/maps/d/[^"\'\s]*?[?&](?:amp;)?mid=([\w-]+)', h)))[:3]
        for i in mids:
            try: out += [p for p in read('https://www.google.com/maps/d/viewer?mid=' + i, 1) if p]
            except Exception as e: print('embedded map', e)
        if out: return out
    out += [p for p in from_page_data(h, url) if p]
    if len(out) > 2: return out
    return out + [p for p in lookup(names(h), url) if p]


def main():
    os.makedirs('results', exist_ok=True)
    for f in sorted(os.listdir('requests')):
        if not re.fullmatch(r'[\w-]{4,40}\.json', f): continue
        NOTFOUND.clear(); path = 'requests/' + f; res = dict(places=[], missed=[], outside=0)
        try:
            for url in json.load(open(path)).get('urls', [])[:8]:
                try:
                    got = [p for p in read(url) if p]; ok = [p for p in got if inside(p)]
                    res['outside'] += len(got) - len(ok); res['places'] += ok
                    if not got: res['missed'].append(dict(url=url, why='No places found on that page'))
                except Exception as e:
                    code = getattr(e, 'code', None); print(url, repr(e))
                    res['missed'].append(dict(url=url, why='That site blocks automatic reading' if code in (401, 403, 429) else 'That page wasn’t found' if code == 404 else 'Couldn’t open that page'))
        except Exception as e: print(f, repr(e))
        seen, keep = set(), []
        for p in res['places']:
            k = (p['name'].lower(), round(p['lat'], 2), round(p['lng'], 2))
            if k not in seen: seen.add(k); keep.append(p)
        have = ' '.join(p['name'].lower() for p in keep); res['places'] = keep[:600]
        res['notfound'] = [n for n in dict.fromkeys(NOTFOUND) if n.lower() not in have][:25]
        for old in os.listdir('results'):
            if old.endswith('.json') and old != f: os.remove('results/' + old)
        json.dump(res, open('results/' + f, 'w'), ensure_ascii=False); os.remove(path); print(f, len(keep), 'places')


if __name__ == '__main__': main()
