"""
Redwood hail swaths from NOAA MRMS radar (MESH, Maximum Estimated Size of Hail), public NOAA data on AWS.
One file per storm day: the 24-hour max MESH ending 12:00 UTC (the SPC storm day convention).
Output (on the `data` branch):
  blocks/<latblock>_<lonblock>.json  {"<lat100>_<lon100>": [[yyyymmdd, size_hundredths_inch], ...]}  0.1 degree blocks, 0.01 degree cells
  days/<yyyymmdd>.json               [[lat100, lon100, size_hundredths], ...] cells with hail >= 0.5 inch
  days/<yyyymmdd>.reports.json       [[lat100, lon100, size_hundredths, source], ...] ground hail reports for the storm day
                                     (NWS storm reports through Iowa State, plus CoCoRaHS observers)
  calib.json                         every ground report matched to the biggest MESH within 5 km, newest first, plus a summary
  state.json                         {"done": [yyyymmdd, ...], "updated": iso}
Cells are floor(lat*100), floor(lon*100), the same grid the door map uses.
"""
import gzip, json, os, re, sys, time, datetime as dt, urllib.request
import numpy as np, pygrib

BUCKET = 'https://noaa-mrms-pds.s3.amazonaws.com'
PROD = 'CONUS/MESH_Max_1440min_00.50'
BBOX = (-98.9, 31.4, -95.2, 37.0)   # W S E N: OKC, Tulsa, Ardmore, DFW markets and 90 miles around DFW
MIN_MM = 12.7                        # half inch
FIRST = dt.date(2020, 10, 15)
OUT = sys.argv[1] if len(sys.argv) > 1 else 'out'
MAX_DAYS = int(os.environ.get('MAX_DAYS', '400'))
UA = {'User-Agent': 'RedwoodHailEngine/1.0'}

def get(u, tries=3):
    for i in range(tries):
        try: return urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=120).read()
        except Exception:
            if i == tries - 1: raise
            time.sleep(5)

def key_for(day):
    """Storm day D (12Z D to 12Z D+1): the file at or just before 12:00 UTC on D+1."""
    nxt = day + dt.timedelta(days=1)
    x = get(f'{BUCKET}/?list-type=2&prefix={PROD}/{nxt:%Y%m%d}/').decode()
    keys = re.findall(r'<Key>([^<]+)</Key>', x)
    want = f'{nxt:%Y%m%d}-120000'
    exact = [k for k in keys if want in k]
    if exact: return exact[0]
    near = sorted(k for k in keys if re.search(r'-(1[01]\d{4}|120000)\.grib2', k))
    return near[-1] if near else None

GRID = None
def cells(day):
    global GRID
    k = key_for(day)
    if not k: return None
    open('/tmp/m.grib2', 'wb').write(gzip.decompress(get(f'{BUCKET}/{k}')))
    g = pygrib.open('/tmp/m.grib2').message(1)
    v = g.values
    if GRID is None:
        lats, lons = g.latlons()
        if lons.max() > 180: lons = lons - 360
        m = (lats >= BBOX[1]) & (lats <= BBOX[3]) & (lons >= BBOX[0]) & (lons <= BBOX[2])
        GRID = (m, np.floor(lats[m] * 100 + 1e-6).astype(int), np.floor(lons[m] * 100 + 1e-6).astype(int))
    m, la, lo = GRID
    vals = np.asarray(v)[m]
    hit = vals >= MIN_MM
    return [(int(a), int(b), int(round(s / 25.4 * 100))) for a, b, s in zip(la[hit], lo[hit], vals[hit])]

# ---------- Ground reports and MESH check (Caleb, 12/27: sharper hail maps) ----------
WFOS = 'OUN,TSA,FWD,SJT,AMA,LUB,ICT,SGF,LZK,SHV'

def iem_reports(day):
    """NWS local storm reports (spotters, public, mPING relays) for the storm day, hail only."""
    a = dt.datetime(day.year, day.month, day.day, 12); b = a + dt.timedelta(days=1)
    f = lambda t: t.strftime('%Y%m%d%H%M')
    u = f'https://mesonet.agron.iastate.edu/geojson/lsr.php?sts={f(a)}&ets={f(b)}&wfos={WFOS}'
    out = []
    for ft in json.loads(get(u)).get('features', []):
        p = ft.get('properties', {})
        if p.get('type') != 'H': continue
        try: size = float(p.get('magnitude') or 0)
        except ValueError: continue
        lon, lat = ft['geometry']['coordinates'][:2]
        if size > 0: out.append((lat, lon, size, 'NWS ' + str(p.get('source') or 'report')))
    return out

def cocorahs_reports(day):
    """CoCoRaHS hail reports (volunteer observers, rice to softball size) for OK and TX."""
    import csv, io
    out = []
    for stt in ('OK', 'TX'):
        u = ('https://data.cocorahs.org/export/exportreports.aspx?ReportType=Hail&Format=CSV&State=' + stt +
             f'&ReportDateType=reportdate&Date={day.month}/{day.day}/{day.year}&TimesInGMT=False')
        try: rows = list(csv.DictReader(io.StringIO(get(u).decode('utf-8', 'ignore'))))
        except Exception as e: print('cocorahs skip', stt, repr(e)); continue
        for r in rows:
            k = {x.lower().replace(' ', ''): x for x in r}
            la = next((k[x] for x in k if x.startswith('lat')), None); lo = next((k[x] for x in k if x.startswith('lon')), None)
            sz = next((k[x] for x in k if 'largest' in x or 'maxsize' in x or 'max' in x and 'size' in x), None)
            try: lat, lon, size = float(r[la]), float(r[lo]), float(re.sub(r'[^0-9.]', '', r[sz] or '') or 0)
            except Exception: continue
            if size > 0: out.append((lat, lon, size, 'CoCoRaHS'))
    return out

def ground(day):
    rs = []
    for fn in (iem_reports, cocorahs_reports):
        try: rs += fn(day)
        except Exception as e: print('reports skip', fn.__name__, repr(e))
    return [r for r in rs if BBOX[1] <= r[0] <= BBOX[3] and BBOX[0] <= r[1] <= BBOX[2]]

def mesh_near(cell_map, lat, lon):
    """Biggest MESH (hundredths of an inch) within about 5 km of a point. 0.01 degree cells: 5 lat cells, 6 lon cells."""
    a, b = int(np.floor(lat * 100 + 1e-6)), int(np.floor(lon * 100 + 1e-6))
    best = 0
    for da in range(-5, 6):
        for db in range(-6, 7):
            best = max(best, cell_map.get((a + da, b + db), 0))
    return best

def check_day(ymd, cs, reps, calib):
    """Save the day's ground reports and log each one against MESH."""
    if not reps: return
    cm = {(a, b): s for a, b, s in cs}
    json.dump([[int(np.floor(r[0] * 100 + 1e-6)), int(np.floor(r[1] * 100 + 1e-6)), int(round(r[2] * 100)), r[3]] for r in reps],
              open(f'{OUT}/days/{ymd}.reports.json', 'w'), separators=(',', ':'))
    calib['rows'] = [x for x in calib['rows'] if x[0] != ymd]
    for lat, lon, size, src in reps:
        calib['rows'].append([ymd, round(lat, 3), round(lon, 3), int(round(size * 100)), mesh_near(cm, lat, lon), src])

def summarize(calib):
    rows = sorted(calib['rows'], key=lambda x: -x[0])[:5000]
    calib['rows'] = rows
    hit = [r for r in rows if r[4] > 0]
    ratios = sorted(r[3] / r[4] for r in hit)
    calib['summary'] = {
        'reports': len(rows), 'with_mesh_nearby': len(hit), 'no_mesh_nearby': len(rows) - len(hit),
        'median_report_over_mesh': round(ratios[len(ratios) // 2], 2) if ratios else None,
        'mesh_low_by_quarter_inch_or_more': sum(1 for r in hit if r[3] - r[4] >= 25),
        'note': 'Ratio over 1 means ground reports ran bigger than radar. Radar swaths are left as NOAA built them; this file is the check.',
        'updated': dt.datetime.utcnow().isoformat() + 'Z'}

def main():
    os.makedirs(f'{OUT}/blocks', exist_ok=True); os.makedirs(f'{OUT}/days', exist_ok=True)
    sp = f'{OUT}/state.json'
    st = json.load(open(sp)) if os.path.exists(sp) else {'done': []}
    if st.get('bbox') != list(BBOX):   # coverage changed: rebuild everything
        import shutil
        for d in ('blocks', 'days'): shutil.rmtree(f'{OUT}/{d}', ignore_errors=True); os.makedirs(f'{OUT}/{d}')
        st = {'done': []}
    done = set(st['done'])
    last = (dt.datetime.utcnow() - dt.timedelta(hours=13)).date() - dt.timedelta(days=1)
    todo = [FIRST + dt.timedelta(days=i) for i in range((last - FIRST).days + 1)]
    todo = [d for d in todo if int(f'{d:%Y%m%d}') not in done]
    todo = todo[-3:] + todo[:-3]          # newest days first, then backfill oldest first
    todo = todo[:MAX_DAYS]
    cp = f'{OUT}/calib.json'
    calib = json.load(open(cp)) if os.path.exists(cp) else {'rows': []}
    # Recheck the last 14 days of ground reports each night (late reports trickle in), plus any day named in RECHECK
    recheck = [last - dt.timedelta(days=i) for i in range(14)]
    for x in filter(None, os.environ.get('RECHECK', '').split(',')):
        recheck.append(dt.datetime.strptime(x.strip(), '%Y%m%d').date())
    blocks = {}
    def block(bk):
        if bk not in blocks:
            p = f'{OUT}/blocks/{bk}.json'
            blocks[bk] = json.load(open(p)) if os.path.exists(p) else {}
        return blocks[bk]
    n = 0
    for d in todo:
        ymd = int(f'{d:%Y%m%d}')
        try: cs = cells(d)
        except Exception as e:
            print('skip', ymd, repr(e)); continue
        if cs is None: print('no file', ymd); done.add(ymd); continue
        if cs:
            json.dump([list(c) for c in cs], open(f'{OUT}/days/{ymd}.json', 'w'), separators=(',', ':'))
            for a, b, s in cs:
                ck = f'{a}_{b}'
                lst = block(f'{a // 10}_{b // 10}').setdefault(ck, [])
                if not any(e[0] == ymd for e in lst): lst.append([ymd, s])
        done.add(ymd); n += 1
        print(ymd, len(cs), 'cells')
        if d in recheck:
            check_day(ymd, cs, ground(d), calib); recheck.remove(d)
    for d in recheck:   # days already built: reread their radar cells from the day file and check them
        ymd = int(f'{d:%Y%m%d}'); dp = f'{OUT}/days/{ymd}.json'
        try: cs = [tuple(c) for c in json.load(open(dp))] if os.path.exists(dp) else (cells(d) or [])
        except Exception as e: print('recheck skip', ymd, repr(e)); continue
        reps = ground(d)
        if reps: print(ymd, len(reps), 'ground reports')
        check_day(ymd, cs, reps, calib)
    for bk, data in blocks.items():
        json.dump(data, open(f'{OUT}/blocks/{bk}.json', 'w'), separators=(',', ':'))
    # Keep only 14 days of day files (the blocks hold the history)
    cut = int(f'{(last - dt.timedelta(days=14)):%Y%m%d}')
    for f in os.listdir(f'{OUT}/days'):
        if int(f[:8]) < cut: os.remove(f'{OUT}/days/{f}')
    summarize(calib)
    json.dump(calib, open(cp, 'w'), separators=(',', ':'))
    json.dump({'done': sorted(done), 'updated': dt.datetime.utcnow().isoformat() + 'Z', 'first': FIRST.isoformat(), 'bbox': list(BBOX)},
              open(sp, 'w'), separators=(',', ':'))
    print('processed', n, 'days;', len(todo) - n, 'skipped')

if __name__ == '__main__':
    main()
