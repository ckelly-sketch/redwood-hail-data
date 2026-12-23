"""
Redwood hail swaths from NOAA MRMS radar (MESH, Maximum Estimated Size of Hail), public NOAA data on AWS.
One file per storm day: the 24-hour max MESH ending 12:00 UTC (the SPC storm day convention).
Output (on the `data` branch):
  blocks/<latblock>_<lonblock>.json  {"<lat100>_<lon100>": [[yyyymmdd, size_hundredths_inch], ...]}  0.1 degree blocks, 0.01 degree cells
  days/<yyyymmdd>.json               [[lat100, lon100, size_hundredths], ...] cells with hail >= 0.5 inch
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
    for bk, data in blocks.items():
        json.dump(data, open(f'{OUT}/blocks/{bk}.json', 'w'), separators=(',', ':'))
    # Keep only 14 days of day files (the blocks hold the history)
    cut = int(f'{(last - dt.timedelta(days=14)):%Y%m%d}')
    for f in os.listdir(f'{OUT}/days'):
        if int(f[:8]) < cut: os.remove(f'{OUT}/days/{f}')
    json.dump({'done': sorted(done), 'updated': dt.datetime.utcnow().isoformat() + 'Z', 'first': FIRST.isoformat(), 'bbox': list(BBOX)},
              open(sp, 'w'), separators=(',', ':'))
    print('processed', n, 'days;', len(todo) - n, 'skipped')

if __name__ == '__main__':
    main()
