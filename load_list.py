"""Reads the links in requests/*.json and writes the places it finds to results/<same name>.
Finds places from Google My Maps, KML/KMZ/GPX/GeoJSON files, tables and lists with coordinates,
page data and map links. A page that only names places has those names looked up on OpenStreetMap."""
import html, io, json, os, re, sys, time, urllib.parse, urllib.request, zipfile
import xml.etree.ElementTree as ET

UA = 'outer-world-day-trips/1.0 (+https://github.com/trina-duchess/outer-world)'
BOX = (40.5, 47.7, -124.9, -116.8)
MAX_BYTES, MAX_LOOKUPS, MAX_PAGES = 15_000_000, 90, 15


def get(url):
    if not re.match(r'https?://', url): raise ValueError('Only web links work')
    r = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': '*/*', 'Accept-Language': 'en'}), timeout=40)
    return r.read(MAX_BYTES), r.headers.get('Content-Type', '')


def first(x):
    while isinstance(x, list): x = x[0] if x else ''
    return x


def text(s):
    s = str(first(s) or '')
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


def names(h, base=''):
    """Headings that look like places, each with the link to its own page if it has one."""
    body = re.sub(r'(?is)<(nav|header|footer|aside|form)\b.*?</\1>', ' ', h); seen = []
    for level in (r'h2', r'h3', r'h4', r'strong'):
        got = []
        for m in re.finditer(rf'(?is)<{level}\b[^>]*>(.*?)</{level}>', body):
            x = m[1]; a = re.search(r'(?is)<a\b[^>]*href=["\']([^"\']+)', x)
            if not a:
                before = body[max(0, m.start() - 3000):m.start()]; k = before.lower().rfind('<a ')
                a = re.search(r'(?is)^<a\b[^>]*href=["\']([^"\']+)', before[k:]) if k >= 0 and '</a' not in before[k:].lower() else None
            t = re.sub(r'^\W*#?\d{1,3}\s*[.):–-]\s*', '', text(x)); t = re.split(r'\s[–—|]\s|\s-\s|:\s', t)[0].strip(' .')
            if 3 < len(t) < 70 and not SKIP.search(t) and len(t.split()) < 10 and t not in [g[0] for g in got]: got.append((t, urllib.parse.urljoin(base, html.unescape(a[1])).split('#')[0] if a else ''))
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


PAGE = r'(?:page|paged|pg|pagenum|page_num|pageno|start|offset)'


def more_pages(url, h):
    """The other pages of a list that is split up: ?page=2, /page/2/ and the like."""
    def key(u):
        s = urllib.parse.urlsplit(u); q = [(k, v) for k, v in urllib.parse.parse_qsl(s.query, keep_blank_values=True)]
        n = next((v for k, v in q if re.fullmatch(PAGE, k, re.I) and v.isdigit()), None); m = re.search(r'/page/(\d+)/?$', s.path)
        path = re.sub(r'/page/\d+/?$', '', s.path).rstrip('/')
        return (s.netloc.replace('www.', ''), path, tuple(sorted((k, v) for k, v in q if v and not re.fullmatch(PAGE, k, re.I)))), (m[1] if m else n)
    home, n0 = key(url); seen, out, todo = {n0}, [], [h]
    # A link with no number is the same page as the first one in the list.
    while todo and len(out) < MAX_PAGES:
        for a in re.findall(r'(?is)<a\b[^>]*href=["\']([^"\'#]+)', todo.pop(0)):
            u = urllib.parse.urljoin(url, html.unescape(a)); k, n = key(u)
            if k != home or n is None or n in seen or len(out) >= MAX_PAGES: continue
            seen.add(n)
            try: x = get(u)[0].decode('utf-8', 'replace')
            except Exception as e: print('page', u, repr(e)); continue
            out.append(x); todo.append(x); time.sleep(.3)
    return out


def from_own_pages(found, url):
    """Open each place's own page for its address. Anything that repeats across pages is the site's own address."""
    host = urllib.parse.urlsplit(url).netloc.replace('www.', ''); facts, out, rest = [], [], []
    for n, u in found[:MAX_LOOKUPS]:
        f = None
        if u and urllib.parse.urlsplit(u).netloc.replace('www.', '') == host and u.rstrip('/') != url.rstrip('/'):
            try: f = page_facts(get(u)[0].decode('utf-8', 'replace'))
            except Exception as e: print('own page', u, repr(e))
            time.sleep(.3)
        facts.append((n, u, f))
    count = {}
    for _, _, f in facts:
        for x in set(f[0]) | set(f[1]) if f else (): count[x] = count.get(x, 0) + 1
    common = {x for x, c in count.items() if c > 2 or (c > 1 and len(facts) < 5)}
    for n, u, f in facts:
        p = None
        if f:
            adds = [a for a in dict.fromkeys(f[1]) if a not in common][:2]
            s = next((s for s in f[0] if s not in common), None); got = adds[0] if adds else ''
            p = place(n, s[0], s[1], f[2][:200], u) if s else None
            for a in adds if not p else ():
                g = geocode(a)
                if g: p = place(n, g[0], g[1], f[2][:200], u); got = a; break
            if p and inside(p):
                if got: p['address'] = got[:140]
            else: p = None
        if p: out.append(p)
        else:
            q = lookup([n], u or url)
            if f and q and q[0]: q[0]['note'] = f[2][:200]
            out += [x for x in q if x]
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
    sheets = [h] + (more_pages(url, h) if depth == 0 else []); print(url, len(sheets), 'pages')
    out = [p for x in sheets for p in from_rows(x, url) if p]
    if len(out) > 2: return out
    if depth == 0:
        mids = list(dict.fromkeys(re.findall(r'google\.[a-z.]+/maps/d/[^"\'\s]*?[?&](?:amp;)?mid=([\w-]+)', h)))[:3]
        for i in mids:
            try: out += [p for p in read('https://www.google.com/maps/d/viewer?mid=' + i, 1) if p]
            except Exception as e: print('embedded map', e)
        if out: return out
    out += [p for x in sheets for p in from_page_data(x, url) if p]
    if len(out) > 2: return out
    found = {}
    for x in sheets:
        for n, u in names(x, url): found.setdefault(n, u)
    return out + from_own_pages(list(found.items()), url)


STREET = r"(?:street|st|avenue|ave|road|rd|highway|hwy|drive|dr|lane|ln|boulevard|blvd|way|court|ct|loop|place|pl|parkway|pkwy|circle|terrace|trail|route|99[ew])"
ABBR = {'OR': 'OR', 'ORE': 'OR', 'OREGON': 'OR', 'WA': 'WA', 'WASHINGTON': 'WA'}


def addresses(t):
    """Street addresses in plain text, such as 895 W Main St, Silverton, OR 97381."""
    out = []
    for m in re.finditer(r"[,\s|•·]+(OR|Ore|Oregon|OREGON|WA|Washington)\b\.?[,\s]*(\d{5})?(?:-\d{4})?", t):
        pre = t[max(0, m.start() - 90):m.start()]
        for n in reversed(list(re.finditer(r'(?<![\w.-])\d{1,6}(?=\s+\S)', pre))):
            a = pre[n.start():]
            k = re.search(rf'(?i)^\d+\s+(?:[\w.\'’#-]+\s+){{0,5}}?{STREET}\b\.?', a)
            if k and len(a) > k.end() + 2:
                out.append(re.sub(r'\s*[|•·]\s*|\s+,', ', ', f"{a}, {ABBR[m[1].upper()]} {m[2] or ''}").strip()); break
    return out


def page_facts(h):
    """What one page says about where it is: exact spots, then written addresses."""
    spots, adds = [], []
    def walk(x):
        if isinstance(x, list): [walk(y) for y in x]
        elif isinstance(x, dict):
            a, g = first(x.get('address')), first(x.get('geo'))
            if isinstance(a, dict) and a.get('streetAddress'):
                whole = addresses(text(a['streetAddress']))
                v = {k: text(a.get(k)) for k in ('streetAddress', 'addressLocality', 'addressRegion', 'postalCode')}
                reg = ABBR.get((v['addressRegion'] or 'OR').upper(), v['addressRegion'])
                adds.append(whole[0] if whole else ', '.join(t for t in (v['streetAddress'].rstrip(' .,'), v['addressLocality'], f"{reg} {v['postalCode']}".strip()) if t))
            elif isinstance(a, str): adds.extend(addresses(text(a)))
            if isinstance(g, dict) and g.get('latitude'): spots.append((str(first(g['latitude'])), str(first(g.get('longitude')))))
            [walk(y) for y in x.values()]
    for s in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', h):
        try: walk(json.loads(s))
        except ValueError: pass
    meta = {}
    for tag in re.findall(r'(?is)<meta\b[^>]*>', h):
        k = re.search(r'(?i)(?:name|property)=["\']([^"\']+)', tag); v = re.search(r'(?is)content=(?:"([^"]*)"|\'([^\']*)\')', tag)
        if k and v: meta.setdefault(k[1].lower(), html.unescape(v[1] or v[2] or ''))
    if meta.get('place:location:latitude'): spots.append((meta['place:location:latitude'], meta.get('place:location:longitude')))
    g = re.match(r'\s*(-?\d+\.\d+)\s*[;,]\s*(-?\d+\.\d+)', meta.get('geo.position') or meta.get('icbm') or '')
    if g: spots.append((g[1], g[2]))
    for u in re.findall(r'(?i)(?:href|src)=["\']([^"\']*(?:google\.[a-z.]+/maps|maps\.google|maps\.apple)[^"\']*)', h):
        s = map_spot(u)
        if s: spots.append(s)
        q = re.search(r'[?&](?:q|query|daddr|destination|address)=([^&]+)', html.unescape(u))
        if q: adds.extend(addresses(urllib.parse.unquote_plus(q[1])))
    t = text(h); adds.extend(addresses(t))
    for m in re.finditer(rf"(?i:address):?\s*(\d{{1,6}}\s+(?:[\w.'’#-]+\s+){{0,5}}?(?i:{STREET})\b\.?),?\s+(?!Directions|Hours|Phone|Map|Get|View|Visit|Parking|Contact|Open|Call|This|The|Transit)([A-Z][a-z]+(?:\s(?:Valley|Heights|City|Grove|Village|Oswego|Beach|Falls|River|Bay|Point|Angel))?)", t):
        if not any(x.startswith(m[1][:12]) and x.count(',') > 1 for x in adds): adds.append(f"{m[1].rstrip('.')}, {m[2]}, OR")
    # An address needs a number and a town, or a map could send someone to the wrong 4th Ave.
    adds = [x for x in adds if re.match(r'\d', x) and (x.count(',') > 1 or re.search(r'\d{5}$', x))]
    return spots, adds, text(meta.get('og:description') or meta.get('description') or '')


def map_spot(u):
    u = urllib.parse.unquote(html.unescape(u))
    m = re.search(r'!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)', u) or re.search(r'[@=/](4\d\.\d+),\s*(-1[12]\d\.\d+)', u)
    if m: return m[1], m[2]
    m = re.search(r'!2d(-1[12]\d\.\d+)!3d(4\d\.\d+)', u)
    return (m[2], m[1]) if m else None


def geocode(a):
    """A written street address to a point: US Census first, then OpenStreetMap."""
    try:
        q = urllib.parse.urlencode(dict(address=a, benchmark='Public_AR_Current', format='json'))
        r = json.loads(get('https://geocoding.geo.census.gov/geocoder/locations/onelineaddress?' + q)[0])['result']['addressMatches']
        if r: return r[0]['coordinates']['y'], r[0]['coordinates']['x']
    except Exception as e: print('census', a, repr(e))
    try:
        time.sleep(1.1); r = json.loads(get('https://nominatim.openstreetmap.org/search?' + urllib.parse.urlencode(dict(q=a, format='jsonv2', limit=1)))[0])
        if r and r[0].get('addresstype') not in TOWN: return r[0]['lat'], r[0]['lon']
    except Exception as e: print('osm', a, repr(e))


def one(name, url):
    """One place from its own website. The name is the person's; the page supplies the address."""
    near = lambda s: inside(dict(lat=float(s[0]), lng=float(s[1])))
    def good(s):
        try: return near(s)
        except (TypeError, ValueError): return False
    res, spots, adds, note = dict(name=name, source=url), [], [], ''
    if re.search(r'google\.[a-z.]+/maps|maps\.app\.goo\.gl|goo\.gl/maps', url):
        s = map_spot(url)
        if not s:
            r = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=40); s = map_spot(r.geturl()) or map_spot(r.read(MAX_BYTES).decode('utf-8', 'replace'))
        if s and good(s): return dict(res, lat=float(s[0]), lng=float(s[1]), how='map')
    try:
        raw, kind = get(url); c = re.search(r'charset=([\w-]+)', kind); h = raw.decode(c[1] if c else 'utf-8', 'replace'); spots, adds, note = page_facts(h)
        if not adds:
            seen = {url.split('#')[0].rstrip('/')}; root = urllib.parse.urlsplit(url).netloc.replace('www.', ''); links = []
            for a, t in re.findall(r'(?is)<a\b[^>]*href=["\']([^"\'#]+)[^>]*>(.*?)</a>', h):
                u = urllib.parse.urljoin(url, html.unescape(a)).split('#')[0]; w = (urllib.parse.urlsplit(u).path + ' ' + text(t)).lower()
                k = next((i for i, x in enumerate(('contact', 'direction', 'location', 'find-us', 'find us', 'getting here', 'visit', 'about', 'hours')) if x in w), None)
                if k is not None and urllib.parse.urlsplit(u).netloc.replace('www.', '') == root and u.rstrip('/') not in seen: seen.add(u.rstrip('/')); links.append((k, u))
            for _, u in sorted(links)[:4]:
                try: s2, a2, _n = page_facts(get(u)[0].decode('utf-8', 'replace'))
                except Exception as e: print(u, repr(e)); continue
                spots += s2; adds += a2
                if adds: break
    except Exception as e:
        print(url, repr(e)); res['why'] = 'blocked' if getattr(e, 'code', None) in (401, 403, 429) else 'missing' if getattr(e, 'code', None) == 404 else 'unopened'
    if note: res['note'] = note[:200]
    spots = [s for s in spots if good(s)]; ranked = list(dict.fromkeys(adds))[:4]
    if ranked: res['address'] = ranked[0][:140]
    if spots: return dict(res, lat=float(spots[0][0]), lng=float(spots[0][1]), how='page')
    for a in ranked:
        s = geocode(a)
        if s and good(s): return dict(res, address=a[:140], lat=float(s[0]), lng=float(s[1]), how='address')
    if not ranked:
        got = [p for p in lookup([name], url) if p and inside(p)]
        if got: return dict(res, lat=got[0]['lat'], lng=got[0]['lng'], how='name')
    return res


def main():
    os.makedirs('results', exist_ok=True)
    for f in sorted(os.listdir('requests')):
        if not re.fullmatch(r'[\w-]{4,40}\.json', f): continue
        NOTFOUND.clear(); path = 'requests/' + f; res = dict(places=[], missed=[], outside=0)
        try:
            ask = json.load(open(path))
            if isinstance(ask.get('one'), dict): res['one'] = one(str(ask['one'].get('name', ''))[:80], str(ask['one'].get('url', ''))[:1500])
            for url in ask.get('urls', [])[:8]:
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
            try: age = time.time() - int(old[1:-5], 36) / 1000
            except ValueError: age = 1e9
            if old.endswith('.json') and old != f and age > 3600: os.remove('results/' + old)
        json.dump(res, open('results/' + f, 'w'), ensure_ascii=False); os.remove(path); print(f, len(keep), 'places')


if __name__ == '__main__': main()
