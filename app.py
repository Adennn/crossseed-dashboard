#!/usr/bin/env python3
"""Cross-seed dashboard: what cross-seed added to qBittorrent and how much it uploads.

Python stdlib only. Read-only towards everything else:
  - qBittorrent Web API (GET torrents/info and transfer/info only; login is the only POST)
  - cross-seed's SQLite DB and logs (read-only mount): match decisions, searches per indexer, activity
  - optional trackers.json: display names, seeding rules and account ratio floors per tracker
Its own SQLite DB (STATE_DIR/crossseed-dash.db) holds upload snapshots every 30 minutes.
Never returns tracker URLs, passkeys or cross-seed download links: only hostnames.

Settings and tasks are off unless CONTROL=on. Changes are only queued here (STATE_DIR/queue);
crossseed-ctl.py applies them. See README.md.
"""
import base64, hashlib, hmac, http.cookiejar, http.server, ipaddress, json, os, re, socket, socketserver, sqlite3, threading, time, urllib.error, urllib.parse, urllib.request

E = os.environ.get
VERSION = "1.5.4"
QB = E("QB_URL", "http://qbittorrent:8080").rstrip("/")
CS_DIR = E("CROSSSEED_CONFIG_DIR", "/cross-seed")
CS_DB = E("CROSSSEED_DB", os.path.join(CS_DIR, "cross-seed.db"))
STATE_DIR = E("STATE_DIR", "/state")
STATE = os.path.join(STATE_DIR, "crossseed-dash.db")
STATIC = E("STATIC_DIR", "/app/static")
TRACKERS_FILE = E("TRACKERS_FILE", "/config/trackers.json")
SNAP_EVERY = int(E("SNAP_SECONDS", "1800"))
PORT = int(E("PORT", "8095"))
DEMO = E("DEMO", "") not in ("", "0", "false", "no")
CACHE_FOR = 60
TIMEOUT = 15
# once a day, ask GitHub for the latest release so the page can say when there's a newer version.
# UPDATE_CHECK=off turns it off; demo mode never checks. UPDATE_CHECK_URL is only for tests.
REPO = "Adennn/crossseed-dashboard"
UPDATE_CHECK = not DEMO and E("UPDATE_CHECK", "on").lower() not in ("off", "0", "false", "no")
UPDATE_URL = E("UPDATE_CHECK_URL", "https://api.github.com/repos/%s/releases/latest" % REPO)
UPDATE_EVERY, UPDATE_RETRY = 86400, 6 * 3600

# how a torrent counts as a cross-seed: cross-seed's tag, its link category, or a save path under one of its linkDirs
XS_TAGS = {x.strip() for x in E("XSEED_TAGS", "cross-seed").split(",") if x.strip()}
XS_CAT = E("XSEED_CATEGORY_PREFIX", "cross-seed")
LINK_DIRS = [x.strip().rstrip("/") for x in E("LINK_DIRS", "").split(",") if x.strip()]
DATA_DIRS = [x.strip().rstrip("/") for x in E("DATA_DIRS", "").split(",") if x.strip()]
MATCH = ("MATCH", "MATCH_SIZE_ONLY", "MATCH_PARTIAL")
# indexers to leave off the page (regex on the indexer name), e.g. ones you removed but whose history is still in cross-seed.db
HIDE = re.compile(E("HIDE_INDEXERS", "") or r"(?!x)x", re.I)


def trackers_path():
    """Edits from the page live in STATE_DIR/trackers.json; until the first edit, TRACKERS_FILE is used."""
    own = os.path.join(STATE_DIR, "trackers.json")
    return own if os.path.exists(own) else TRACKERS_FILE


def trackers_raw():
    p = trackers_path()
    try:
        with open(p) as f: return json.load(f)
    except FileNotFoundError: return {}
    except Exception as e:
        print("couldn't read %s: %s" % (p, e), flush=True); return {}


def load_trackers():
    """trackers.json -> (aliases, display names, rules, ratio floors). All optional."""
    raw = trackers_raw()
    alias, names, rl, floors = {}, {}, {}, {}
    for host, t in (raw.get("trackers") or {}).items():
        host = host.lower()
        if t.get("name"): names[host] = t["name"]
        for a in t.get("aliases") or []: alias[a.lower()] = host
        if t.get("seed_days") or t.get("ratio") or t.get("formula"):
            rl[host] = {"days": t.get("seed_days"), "ratio": t.get("ratio"), "formula": t.get("formula") or "",
                        "notes": t.get("notes") or "", "bonus": bool(t.get("bonus_points"))}
        if t.get("ratio_floor"): floors[host] = float(t["ratio_floor"])
    return alias, names, rl, floors


ALIAS, PRETTY, RULES, FLOORS = load_trackers()


SUFFIX2 = {"co.uk", "org.uk", "me.uk", "ac.uk", "com.au", "net.au", "org.au", "co.nz", "net.nz", "org.nz", "com.br", "net.br",
           "co.jp", "ne.jp", "or.jp", "co.kr", "or.kr", "com.cn", "net.cn", "com.tw", "com.hk", "co.in", "net.in", "co.za", "com.mx",
           "com.ar", "com.tr", "com.pl", "net.pl", "com.ua", "co.il", "com.sg", "com.my", "co.id", "com.ru", "co.at", "or.at"}


def tracker_of(url):
    """Hostname -> registrable domain (last two labels) -> alias. Never returns the URL itself."""
    host = urllib.parse.urlparse(url or "").hostname or ""
    if not host: return ""
    if host.count(".") >= 2 and not host.replace(".", "").isdigit():
        parts = host.split(".")
        # keep three labels under two-part public suffixes (tracker.example.co.uk -> example.co.uk)
        host = ".".join(parts[-3:] if ".".join(parts[-2:]) in SUFFIX2 else parts[-2:])
    return ALIAS.get(host, host)


def pretty(host):
    if host in PRETTY: return PRETTY[host]
    if not host: return "unknown"
    return host.rsplit(".", 1)[0].capitalize() if "." in host and not host.replace(".", "").isdigit() else host


def ro(path):
    c = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=10)
    c.execute("pragma temp_store=memory")
    return c


# ---------------------------------------------------------------- qBittorrent
class Qbit:
    def __init__(self):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.ok = False
        self.lock = threading.Lock()

    def login(self):
        body = urllib.parse.urlencode({"username": E("QB_USER", ""), "password": E("QB_PASS", "")}).encode()
        with self.op.open(urllib.request.Request(QB + "/api/v2/auth/login", data=body, headers={"Referer": QB}), timeout=TIMEOUT) as r:
            if r.read().strip() not in (b"Ok.", b""): raise RuntimeError("qBittorrent login failed")
        self.ok = True

    def get(self, path):
        with self.lock:
            for attempt in (0, 1):
                if not self.ok: self.login()
                try:
                    with self.op.open(QB + path, timeout=TIMEOUT) as r: return json.loads(r.read())
                except urllib.error.HTTPError as e:
                    if e.code == 403 and attempt == 0: self.ok = False; continue
                    raise


QBC = Qbit()


def link_dir_of(save_path):
    """The linkDir a save path sits in, or None."""
    sp = (save_path or "").rstrip("/")
    return next((d for d in LINK_DIRS if sp == d or sp.startswith(d + "/")), None)


def is_xseed(t):
    return (bool(XS_TAGS & {x.strip() for x in (t.get("tags") or "").split(",")})
            or bool(XS_CAT and (t.get("category") or "").startswith(XS_CAT))
            or link_dir_of(t.get("save_path")) is not None)


# ---------------------------------------------------------------- own snapshots
def state():
    os.makedirs(STATE_DIR, exist_ok=True)
    c = sqlite3.connect(STATE, timeout=10)
    c.executescript("""
      CREATE TABLE IF NOT EXISTS snaps(hash TEXT, ts REAL, uploaded INTEGER);
      CREATE INDEX IF NOT EXISTS snaps_hash ON snaps(hash, ts);
      CREATE TABLE IF NOT EXISTS torrents(hash TEXT PRIMARY KEY, name TEXT, tracker TEXT, xseed INTEGER,
                                          added REAL, size INTEGER, last_seen REAL);""")
    return c


def snapshot():
    ts = time.time()
    tl = QBC.get("/api/v2/torrents/info")
    c = state()
    try:
        with c:
            for t in tl:
                c.execute("INSERT INTO snaps VALUES(?,?,?)", (t["hash"], ts, t.get("uploaded") or 0))
                c.execute("INSERT INTO torrents VALUES(?,?,?,?,?,?,?) ON CONFLICT(hash) DO UPDATE SET name=excluded.name,"
                          " tracker=CASE WHEN excluded.tracker!='' THEN excluded.tracker ELSE torrents.tracker END,"
                          " xseed=excluded.xseed, size=excluded.size, last_seen=excluded.last_seen",
                          (t["hash"], t.get("name"), tracker_of(t.get("tracker")), int(is_xseed(t)), t.get("added_on"), t.get("size"), ts))
    finally: c.close()


def compact():
    """Keep the snapshot table small: every snapshot for 14 days, then one an hour, and one a day after 120 days.
    (1,000 torrents every 30 minutes would otherwise add 17 million rows a year.)"""
    now = time.time()
    c = state()
    try:
        with c:
            c.execute("CREATE INDEX IF NOT EXISTS snaps_ts ON snaps(ts)")
            for older, bucket in ((now - 120 * 86400, 86400), (now - 14 * 86400, 3600)):
                c.execute("DELETE FROM snaps WHERE ts < ? AND rowid NOT IN (SELECT max(rowid) FROM snaps WHERE ts < ? GROUP BY hash, CAST(ts / ? AS INTEGER))",
                          (older, older, bucket))
            c.execute("DELETE FROM torrents WHERE last_seen < ?", (now - 400 * 86400,))
        c.execute("PRAGMA optimize")
    finally: c.close()


def snapshotter():
    time.sleep(5)
    last_compact = 0
    while True:
        try: snapshot()
        except Exception as e: print("snapshot error:", type(e).__name__, e, flush=True)
        if time.time() - last_compact > 86400:
            try: compact(); last_compact = time.time()
            except Exception as e: print("compact error:", type(e).__name__, e, flush=True)
        time.sleep(SNAP_EVERY)


# ---------------------------------------------------------------- history (deltas per torrent)
def history_points():
    """{hash: [(ts, uploaded), ...]} from our own snapshots."""
    pts = {}
    try:
        c = state()
        try:
            # the page looks back at most 120 days (30-day windows, 120 days of hourly chart)
            for h, ts, up in c.execute("SELECT hash, ts, uploaded FROM snaps WHERE ts >= ?", (time.time() - 125 * 86400,)):
                pts.setdefault(h, []).append((ts, up or 0))
        finally: c.close()
    except Exception as e:
        print("history read error: %s" % e, flush=True)
    for v in pts.values(): v.sort()
    return pts


def deltas(points):
    """[(ts, bytes uploaded since previous point)]; a drop (torrent re-added) counts as 0."""
    out = []
    for (t0, u0), (t1, u1) in zip(points, points[1:]):
        d = u1 - u0
        if d > 0: out.append((t1, d))
    return out


def since(points, cutoff, current):
    """Upload since `cutoff` using the last point at or before it (or the first point after it)."""
    if not points: return None
    base = None
    for ts, up in points:
        if ts <= cutoff: base = up
        else: break
    if base is None:
        base = points[0][1]   # history starts after the cutoff: count from the first point
    return max(0, current - base)


# ---------------------------------------------------------------- cross-seed DB
def crossseed_db():
    c = ro(CS_DB)
    try:
        dec = c.execute("SELECT d.info_hash, d.decision, d.first_seen, d.last_seen, d.guid, s.name FROM decision d "
                        "JOIN searchee s ON s.id = d.searchee_id").fetchall()
        idx = c.execute("SELECT id, name, active, status, trackers FROM indexer").fetchall()
        now_ms = time.time() * 1000
        searches = {}
        for iid, n7, n1, last, nall in c.execute(
                "SELECT indexer_id, sum(last_searched >= ?), sum(last_searched >= ?), max(last_searched), count(*) FROM timestamp GROUP BY indexer_id",
                (now_ms - 7 * 86400e3, now_ms - 86400e3)):
            searches[iid] = (n7 or 0, n1 or 0, (last or 0) / 1000, nall or 0)
        searchees = c.execute("SELECT count(*) FROM searchee").fetchone()[0]
        jobs = c.execute("SELECT name, last_run FROM job_log").fetchall()
    finally: c.close()
    by_hash, by_tracker = {}, {}
    for ih, decision, first, last, guid, sname in dec:
        host = tracker_of(guid)
        b = by_tracker.setdefault(host, {"tracker": pretty(host), "host": host, "matches": 0, "rejected": 0, "matches_30d": 0})
        if decision in MATCH:
            b["matches"] += 1
            if first and first >= now_ms - 30 * 86400e3: b["matches_30d"] += 1
            if ih: by_hash[ih.lower()] = {"decision": decision, "source": sname, "found": (first or 0) / 1000, "host": host}
        else: b["rejected"] += 1
    def host_of(name, trk):
        try:
            for t in json.loads(trk or "[]"):
                h = tracker_of("http://" + t)
                if h: return h
        except ValueError: pass
        low = (name or "").lower()
        return next((h for h, p in PRETTY.items() if low.startswith(p.lower())), "")
    indexers = []
    for i, n, a, st, trk in idx:
        if HIDE.search(n or ""): continue
        s7, s1, last, sall = searches.get(i, (0, 0, 0, 0))
        h = host_of(n, trk)
        indexers.append({"name": n, "active": bool(a), "status": st or "", "searches_7d": s7, "searches_24h": s1,
                         "last_search": last, "searches_all": sall, "host": h, "tracker": pretty(h)})
    # hit rate per tracker: matches found there / searches sent to every indexer for that tracker
    per_host = {}
    for x in indexers: per_host[x["host"]] = per_host.get(x["host"], 0) + x["searches_all"]
    for b in by_tracker.values(): b["searches"] = per_host.get(b["host"], 0)
    return {"by_hash": by_hash, "by_tracker": sorted((b for b in by_tracker.values() if not HIDE.search(b["host"])), key=lambda b: -b["matches"]),
            "indexers": sorted(indexers, key=lambda x: -x["last_search"]), "searchees": searchees,
            "jobs": {n: (t or 0) / 1000 for n, t in jobs},
            "decisions": {d: sum(1 for x in dec if x[1] == d) for d in sorted({x[1] for x in dec})}}


# ---------------------------------------------------------------- cross-seed logs (activity, backfill)
LOGS = os.path.join(os.path.dirname(CS_DB), "logs")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.\d+)?\s+(\w+): (.*)$")
FOUND = re.compile(r"Found (.+?) \[[0-9a-f]+\.*\] on (.+?) by (\w+)")
URL = re.compile(r"https?://[^\s\"')]+")
log_cache = {"t": 0, "v": None}


def clean(msg):
    """Strip URLs (they can carry passkeys or API keys) down to their hostname."""
    return URL.sub(lambda m: "<" + (urllib.parse.urlparse(m.group(0)).hostname or "link") + ">", msg)


def _log_tz():
    """cross-seed writes log times in its container's time zone: UTC unless you set TZ on it (then set CROSSSEED_TZ too)."""
    name = E("CROSSSEED_TZ", "UTC")
    if name.upper() in ("UTC", "ETC/UTC", "GMT", ""): return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception as e:
        print("CROSSSEED_TZ %r not usable (%s); reading cross-seed's log times as UTC" % (name, type(e).__name__), flush=True)
        return None


LOG_TZ = _log_tz()


def parse_log(path, since_ts=0):
    import calendar, datetime
    with open(path, errors="replace") as f:
        for raw in f:
            m = LINE.match(ANSI.sub("", raw.rstrip("\n")))
            if not m: continue
            if LOG_TZ: ts = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=LOG_TZ).timestamp()
            else: ts = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
            if ts >= since_ts: yield ts, m.group(2), m.group(3)


WONT_DELETE = re.compile(r"Will not delete (.+?\.torrent): (.+)$")
WONT_DELETE_KIND = {"torrent is incomplete": "incomplete", "missing metadata from filename": "leftover"}
# "[movie][Some Tracker (cross-seed)]Name[abcdef12...].torrent" -> "Name"
TORRENT_NAME = re.compile(r"cross-seeds/(?:\[[^\]]*\])*(.+?)(?:\[[0-9a-f.]+\])?\.torrent")


def short_msg(msg):
    """Long warnings keep their start and their end, where cross-seed puts the reason."""
    return msg if len(msg) <= 220 else msg[:150] + " … " + msg[-60:]


def torrent_display_name(path):
    m = TORRENT_NAME.search(path.replace("\\", "/"))
    return m.group(1) if m else re.sub(r"\.torrent$", "", path.replace("\\", "/").rsplit("/", 1)[-1])


def warning_group(lvl, msg):
    """Group key and starting entry for one cross-seed warning.

    The key is the whole message with numbers replaced by N, so cross-seed's hourly inject retries
    ("Will not delete <file>.torrent: <reason>") are grouped by file AND reason, however long the file name is."""
    w = {"msg": short_msg(msg), "level": lvl, "n": 0, "last": 0}
    m = WONT_DELETE.search(msg)
    if m:
        reason = m.group(2).strip()
        w.update(kind=WONT_DELETE_KIND.get(reason, "wont-delete"), file=torrent_display_name(m.group(1)), reason=reason)
    return re.sub(r"\d+", "N", msg), w


def logs():
    if log_cache["v"] is not None and time.time() - log_cache["t"] < 300: return log_cache["v"]
    now = time.time(); cutoff = now - 14 * 86400
    found, rss, injects, warns = [], {}, [], {}
    names = sorted(os.listdir(LOGS)) if os.path.isdir(LOGS) else []
    for n in names:
        if not re.match(r"info\.\d{4}-\d\d-\d\d\.log$", n): continue
        if n[5:15] < time.strftime("%Y-%m-%d", time.gmtime(cutoff)): continue
        for ts, lvl, msg in parse_log(os.path.join(LOGS, n), cutoff):
            m = FOUND.search(msg)
            if m and HIDE.search(m.group(2)) is None:
                found.append({"t": ts, "name": m.group(1), "indexer": m.group(2), "decision": m.group(3),
                              "via": "rss" if "[rss]" in msg else "search"})
            elif "RSS scan complete" in msg:
                mm = re.search(r"checked (\d+) new candidates", msg)
                d = time.strftime("%Y-%m-%d", time.gmtime(ts))
                r = rss.setdefault(d, {"day": d, "scans": 0, "candidates": 0}); r["scans"] += 1; r["candidates"] += int(mm.group(1)) if mm else 0
            elif msg.startswith("[inject] Injected"):
                mm = re.search(r"Injected (\d+)/(\d+) torrents, (\d+) existed", msg)
                if mm: injects.append({"t": ts, "injected": int(mm.group(1)), "of": int(mm.group(2)), "existed": int(mm.group(3))})
            if lvl in ("warn", "error") and ts >= now - 7 * 86400:
                key, w = warning_group(lvl, clean(msg))
                w = warns.setdefault(key, w); w["n"] += 1; w["last"] = max(w["last"], ts)
    # newest backfill run (one-off `cross-seed search` logs written by hand: *backfill*.log)
    bf = None
    runs = [n for n in names if "backfill" in n and n.endswith(".log")]
    if runs:
        n = max(runs, key=lambda x: os.path.getmtime(os.path.join(LOGS, x)))
        path = os.path.join(LOGS, n); mtime = os.path.getmtime(path)
        done = total = 0; start = last = None; hits, fails = [], 0
        for ts, lvl, msg in parse_log(path):
            start = start or ts; last = ts
            mm = re.search(r"\((\d+)/(\d+)\) Searching", msg)
            if mm: done, total = int(mm.group(1)), int(mm.group(2))
            m = FOUND.search(msg)
            if m: hits.append({"t": ts, "name": m.group(1), "indexer": m.group(2), "decision": m.group(3)})
            if "Failed to reach" in msg: fails += 1
        finished = done >= total > 0 and now - mtime > 300
        running = not finished and now - mtime < 900
        rate = (last - start) / max(1, done - 1) if done > 1 and last and start else None
        label = re.sub(r"[-_]?backfill.*$", "", n).replace("-", " + ").strip() or n
        bf = {"file": n, "label": label, "started": start, "last": last, "done": done, "total": total, "found": hits[-20:],
              "matches": sum(1 for h in hits if h["decision"] in MATCH), "fails": fails, "running": running, "finished": finished,
              "eta": (last + rate * (total - done)) if running and rate else None, "per_search": rate}
    found.sort(key=lambda x: -x["t"])
    v = {"found": found[:60], "rss": sorted(rss.values(), key=lambda r: r["day"]), "injects": injects[-200:],
         "warnings": sorted(warns.values(), key=lambda w: -w["last"])[:12], "backfill": bf}
    log_cache.update(t=time.time(), v=v)
    return v


def rules():
    """Seeding rules per tracker host (seed days / ratio / size formula) from trackers.json."""
    return RULES


def rule_hours(rule, size):
    if not rule: return None
    if rule["formula"] in ("size", "avistaz"):   # seed time grows with size: 72 h up to 1 GB, +2 h/GB to 50 GB, then 100*ln(GB) - 219.2 ("avistaz" = old name)
        import math
        gb = (size or 0) / 1e9
        h = 72 if gb <= 1 else 72 + 2 * gb if gb < 50 else 100 * math.log(gb) - 219.2
        return h + 24
    return rule["days"] * 24 if rule["days"] else None


SOURCE = [("Remux", r"remux"), ("Blu-ray", r"blu-?ray|bdrip|brrip"), ("WEB-DL", r"web-?dl|\bweb\b"), ("WEBRip", r"webrip"),
          ("HDTV", r"hdtv"), ("DVD", r"dvd"), ("CAM / TS", r"\bcam\b|\bts\b|telesync|hdcam")]


def release(name):
    src = next((k for k, rx in SOURCE if re.search(rx, name or "", re.I)), "Other")
    res = next((r for r in ("2160p", "1080p", "720p") if r in (name or "").lower()), "SD / other")
    return src, res


# ---------------------------------------------------------------- build the page data
def build():
    now = time.time()
    errors = {}
    try:
        tl = QBC.get("/api/v2/torrents/info")
        tr = QBC.get("/api/v2/transfer/info")
    except Exception as e:
        return {"generated": now, "errors": {"qbittorrent": "%s: %s" % (type(e).__name__, e)}, "control": CONTROL_ON, "auth": AUTH_MODE}
    try: cs = crossseed_db()
    except Exception as e:
        cs = {"by_hash": {}, "by_tracker": [], "indexers": [], "searchees": 0, "jobs": {}, "decisions": {}}
        errors["crossseed"] = "%s: %s" % (type(e).__name__, e)
    pts = history_points()
    rl = rules()
    try: lg = logs()
    except Exception as e:
        lg = {"found": [], "rss": [], "injects": [], "warnings": [], "backfill": None}; errors["logs"] = "%s: %s" % (type(e).__name__, e)

    # what we know about every hash, including torrents since removed from qBittorrent
    meta = {}
    try:
        c = sqlite3.connect(STATE, timeout=10)
        try:
            for h, name, trk, xs in c.execute("SELECT hash, name, tracker, xseed FROM torrents"):
                meta[h] = {"name": name, "tracker": trk, "xseed": bool(xs)}
        finally: c.close()
    except Exception as e: errors["state"] = str(e)
    for t in tl:
        meta[t["hash"]] = {"name": t.get("name"), "tracker": tracker_of(t.get("tracker")) or meta.get(t["hash"], {}).get("tracker", ""),
                           "xseed": is_xseed(t)}
    # a match decision can point at a torrent you already had (e.g. Radarr grabbed that exact release), so it only
    # marks torrents this app has never seen in qBittorrent (removed before it started) as cross-seeds
    for h, d in cs["by_hash"].items():
        if h not in meta: meta[h] = {"name": None, "tracker": d["host"], "xseed": True}

    torrents, trackers = [], {}
    tot = {"xs": {"n": 0, "size": 0, "up": 0, "up24": 0, "up7": 0, "up30": 0, "speed": 0, "zero": 0, "active": 0},
           "other": {"n": 0, "size": 0, "up": 0, "up24": 0, "up7": 0, "up30": 0, "speed": 0}}
    for t in tl:
        h = t["hash"]; xs = is_xseed(t); host = meta[h]["tracker"]
        p = pts.get(h, [])
        up = t.get("uploaded") or 0
        added = t.get("added_on") or 0
        # added inside the window: everything it ever uploaded counts; otherwise use the snapshot history
        u24, u7, u14, u30 = (up if added >= now - d * 86400 else since(p, now - d * 86400, up) for d in (1, 7, 14, 30))
        k = tot["xs" if xs else "other"]
        k["n"] += 1; k["size"] += t.get("size") or 0; k["up"] += up; k["speed"] += t.get("upspeed") or 0
        k["up24"] += u24 or 0; k["up7"] += u7 or 0; k["up30"] += u30 or 0
        b = trackers.setdefault(host, {"tracker": pretty(host), "host": host, "xs_n": 0, "xs_size": 0, "xs_up": 0, "xs_up7": 0, "xs_up30": 0,
                                       "xs_zero": 0, "xs_speed": 0, "own_n": 0, "own_up": 0, "own_up7": 0, "own_up30": 0})
        if xs:
            b["xs_n"] += 1; b["xs_size"] += t.get("size") or 0; b["xs_up"] += up; b["xs_up7"] += u7 or 0; b["xs_up30"] += u30 or 0
            b["xs_speed"] += t.get("upspeed") or 0; b["xs_down"] = b.get("xs_down", 0) + (t.get("downloaded") or 0)
            if up == 0: b["xs_zero"] += 1; k["zero"] += 1
            if (t.get("upspeed") or 0) > 0: k["active"] += 1
            d = cs["by_hash"].get(h, {})
            sp = (t.get("save_path") or "").rstrip("/"); ld = link_dir_of(sp)
            rule = rl.get(host); need_h = rule_hours(rule, t.get("size"))
            seed_h = (t.get("seeding_time") or 0) / 3600
            met = None if not rule else bool((need_h is not None and seed_h >= need_h) or (rule["ratio"] and (t.get("ratio") or 0) >= rule["ratio"]))
            src, res = release(t.get("name"))
            torrents.append({
                "name": t.get("name"), "tracker": pretty(host), "host": host,
                "indexer": sp[len(ld) + 1:].split("/", 1)[0] if ld and sp != ld else "",
                "added": t.get("added_on"), "size": t.get("size"), "uploaded": up, "downloaded": t.get("downloaded") or 0, "up24": u24, "up7": u7, "up30": u30,
                "speed": t.get("upspeed") or 0, "ratio": t.get("ratio"), "state": t.get("state"), "progress": t.get("progress"),
                "seeds": t.get("num_complete"), "leechers": t.get("num_incomplete"), "last_activity": t.get("last_activity"),
                "seeding_time": t.get("seeding_time"), "match": d.get("decision", ""), "source": d.get("source", ""),
                "found": d.get("found"), "up14": u14, "rule_met": met, "rule_hours": need_h, "seed_hours": seed_h,
                "rule_ratio": rule["ratio"] if rule else None, "bonus": bool(rule and rule["bonus"]), "source_type": src, "resolution": res,
                "kind": "tv" if re.search(r"\bS\d{1,2}(E\d{1,3})?\b", t.get("name") or "", re.I) else "movie"})
        else:
            b["own_n"] += 1; b["own_up"] += up; b["own_up7"] += u7 or 0; b["own_up30"] += u30 or 0

    # hourly upload buckets for the chart (browser groups them into local days): cross-seed per tracker vs the rest
    hours = {}
    oldest = None
    for h, p in pts.items():
        m = meta.get(h) or {"xseed": False, "tracker": ""}   # removed before this app saw it
        key = pretty(m["tracker"]) if m["xseed"] else "_other"
        for ts, d in deltas(p):
            if ts < now - 120 * 86400: continue
            hr = int(ts // 3600 * 3600)
            hours.setdefault(hr, {}); hours[hr][key] = hours[hr].get(key, 0) + d
        if p: oldest = min(oldest or p[0][0], p[0][0])

    # breakdowns
    def group(keyf):
        g = {}
        for x in torrents:
            k = keyf(x); b = g.setdefault(k, {"key": k, "n": 0, "size": 0, "up": 0, "up7": 0})
            b["n"] += 1; b["size"] += x["size"] or 0; b["up"] += x["uploaded"]; b["up7"] += x["up7"] or 0
        return sorted(g.values(), key=lambda b: -b["up"])
    match_names = {"MATCH": "Exact match", "MATCH_SIZE_ONLY": "Size match", "MATCH_PARTIAL": "Partial match", "": "Unknown"}
    age = lambda x: ("Under 7 days" if now - (x["added"] or 0) < 7 * 86400 else "7–30 days" if now - (x["added"] or 0) < 30 * 86400 else "Over 30 days")
    bucket = lambda x: ("Nothing yet" if not x["uploaded"] else "Under 1 GB" if x["uploaded"] < 1e9 else "1–10 GB" if x["uploaded"] < 10e9 else "10 GB+")
    return {
        "generated": now, "errors": errors, "history_since": oldest, "snap_every": SNAP_EVERY,
        "control": CONTROL_ON, "auth": AUTH_MODE, "version": VERSION,
        "qb": {"status": tr.get("connection_status"), "up": tr.get("up_info_speed", 0), "down": tr.get("dl_info_speed", 0)},
        "totals": tot,
        "trackers": sorted([b for b in trackers.values() if b["xs_n"] or b["own_n"]], key=lambda b: (-b["xs_up"], -b["xs_n"])),
        "torrents": sorted(torrents, key=lambda x: -(x["added"] or 0)),
        "hours": [[k, v] for k, v in sorted(hours.items())],
        "by_match": [dict(b, key=match_names.get(b["key"], b["key"])) for b in group(lambda x: x["match"])],
        "by_kind": [dict(b, key={"tv": "TV", "movie": "Movies"}[b["key"]]) for b in group(lambda x: x["kind"])],
        "by_age": group(age), "by_upload": group(bucket),
        "by_source": group(lambda x: x["source_type"]), "by_res": group(lambda x: x["resolution"]),
        "floors": FLOORS, "rules": {h: {k: r[k] for k in ("days", "ratio", "formula", "bonus")} for h, r in rl.items()},
        "activity": lg,
        "search": {"indexers": cs["indexers"], "by_tracker": cs["by_tracker"], "searchees": cs["searchees"],
                   "decisions": cs["decisions"], "jobs": cs["jobs"]},
    }


# ---------------------------------------------------------------- setup check: plain-English problems and fixes
def setup_check(b):
    out, errs = [], b.get("errors") or {}
    add = lambda level, title, fix, detail="": out.append({"level": level, "title": title, "fix": fix, "detail": detail})
    q = errs.get("qbittorrent")
    if q:
        low = q.lower()
        if "refused" in low:
            add("bad", "Can't reach qBittorrent at %s" % QB, "Check QB_URL. The port is qBittorrent's Web UI port (often 8080). If qBittorrent runs behind a VPN container such as gluetun, use that container's name and port.", q)
        elif any(x in low for x in ("name or service", "nodename", "name resolution", "gaierror", "not known")):
            add("bad", "The address in QB_URL (%s) doesn't resolve" % QB, "Put the dashboard on the same Docker network as qBittorrent (networks: in the compose file), or use the server's IP address instead of a name.", q)
        elif "login failed" in low or "403" in low or "401" in low:
            add("bad", "qBittorrent rejected the login", "Check QB_USER and QB_PASS. After several wrong passwords qBittorrent bans the address for a while, so wait an hour or restart qBittorrent after fixing it.", q)
        elif "timed out" in low or "timeout" in low:
            add("bad", "qBittorrent didn't answer at %s" % QB, "Check QB_URL and that qBittorrent is running. A firewall can also cause this.", q)
        else:
            add("bad", "Couldn't read from qBittorrent at %s" % QB, "Check QB_URL, QB_USER and QB_PASS.", q)
    if not os.path.isdir(CS_DIR):
        add("bad", "Nothing is mounted at %s" % CS_DIR, "Mount cross-seed's config folder (the one with cross-seed.db and logs/) there, read-only.")
    elif not os.path.exists(CS_DB):
        add("bad", "cross-seed.db isn't in the mounted folder", "Mount the folder that holds cross-seed.db (cross-seed's /config folder), not a folder above or below it.")
    elif errs.get("crossseed"):
        c = errs["crossseed"]
        if "unable to open" in c.lower() or "permission" in c.lower():
            add("bad", "Can't read cross-seed.db", "The dashboard runs as user 1001 and needs read access to cross-seed.db and its folder. cross-seed normally leaves them readable; check the permissions, or change user: in the compose file.", c)
        else:
            add("bad", "Couldn't read cross-seed.db", "Make sure you're on cross-seed v6. If cross-seed is mid-update, this clears up by itself.", c)
    elif not os.path.isdir(LOGS):
        add("tip", "No cross-seed logs found", "The Activity tab reads cross-seed's logs/ folder, which should sit next to cross-seed.db. It appears once cross-seed has run.")
    sp = "" if DEMO else state_problem()
    if errs.get("state") or sp:
        add("bad", "Can't save to %s" % STATE_DIR, state_fix(), sp or errs["state"])
    t = b.get("totals")
    if t and not t["xs"]["n"] and t["other"]["n"]:
        add("warn", "No cross-seeds found in qBittorrent yet", "A torrent counts when it has one of these tags: %s, a category starting with \"%s\", or a save path in LINK_DIRS (%s). If cross-seed is set up differently, change XSEED_TAGS, XSEED_CATEGORY_PREFIX or LINK_DIRS." % (", ".join(sorted(XS_TAGS)) or "none", XS_CAT, ", ".join(LINK_DIRS) or "not set"))
    if PASSWORD in EXAMPLE_PASSWORDS and not DEMO:
        add("bad", "The dashboard password is still the example one", "DASH_PASSWORD is \"%s\", copied from the example compose file, so anyone who has read it can sign in. Change it to a password of your own and restart the container." % PASSWORD)
    if AUTH_MODE == "none" and not DEMO:
        add("warn", "No sign-in is set up", "Anyone who can open this page sees your torrents. Set DASH_PASSWORD, or sign in with your identity provider (OIDC_ISSUER, OIDC_CLIENT_ID, OIDC_CLIENT_SECRET).")
    if t and not RULES and not PRETTY:
        add("tip", "Tell the dashboard about your trackers", "Add names, seeding rules and ratio floors under Trackers → Tracker settings, so it can show which cross-seeds are safe to remove.")
    return out


cache = {"t": 0, "v": None}
clock = threading.Lock()


def data():
    with clock:
        if cache["v"] is None or time.time() - cache["t"] > CACHE_FOR:
            b = demo.build() if DEMO else build()
            b["setup"] = setup_check(b)
            b["version"] = VERSION; b["update"] = newer
            cache["v"] = json.dumps(b).encode(); cache["t"] = time.time()
        return cache["v"]


# ---------------------------------------------------------------- update check
newer = None    # {"version": "1.6.0", "url": "https://github.com/.../releases/tag/v1.6.0"} once a newer release is out


def version_tuple(v):
    m = re.fullmatch(r"v?(\d{1,6})\.(\d{1,6})(?:\.(\d{1,6}))?", str(v or "").strip())
    return tuple(int(x or 0) for x in m.groups()) if m else None


def check_update():
    """Ask GitHub for the latest release and set `newer`. Returns True if GitHub answered. Never raises."""
    global newer
    try:
        req = urllib.request.Request(UPDATE_URL, headers={"Accept": "application/vnd.github+json", "User-Agent": "crossseed-dashboard/" + VERSION})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            tag = str(json.loads(r.read(65536)).get("tag_name") or "").strip()
    except Exception as e:
        print("update check failed (%s); trying again in %d hours" % (type(e).__name__, UPDATE_RETRY // 3600), flush=True)
        return False
    latest, mine = version_tuple(tag), version_tuple(VERSION)
    if not latest or not mine or latest <= mine:
        newer = None
        return bool(latest)
    v = ".".join(map(str, latest))
    if not newer or newer["version"] != v: print("a newer version is out: %s (running %s)" % (v, VERSION), flush=True)
    newer = {"version": v, "url": "https://github.com/%s/releases/tag/%s" % (REPO, urllib.parse.quote(tag))}
    return True


def update_checker():
    while True:
        time.sleep(UPDATE_EVERY if check_update() else UPDATE_RETRY)


# ---------------------------------------------------------------- sign-in
# Three ways to protect the page (password and OIDC can be used together):
#   DASH_PASSWORD (or DASH_PASSWORD_FILE): built-in login with one shared password.
#   OIDC_ISSUER + OIDC_CLIENT_ID + OIDC_CLIENT_SECRET: "Sign in with ..." through your identity provider
#     (Authentik, Authelia, Pocket ID, Keycloak, Zitadel, ...). Authorisation code flow with PKCE.
#   AUTH_HEADER + TRUSTED_PROXIES: a reverse proxy with forward auth signs people in and passes the user
#     name in AUTH_HEADER. Requests that don't come from a trusted proxy with that header are refused.
# Password and OIDC sign-ins get a signed session cookie (SESSION_DAYS).
def _secret_env(name):
    if E(name + "_FILE"):
        with open(E(name + "_FILE")) as f: return f.read().strip()
    return E(name, "")


PASSWORD = _secret_env("DASH_PASSWORD")
EXAMPLE_PASSWORDS = {"pick-a-password"}   # the placeholder in the example compose and Portainer files: anyone can look it up
OIDC_ISSUER = E("OIDC_ISSUER", "").rstrip("/")
OIDC_CLIENT_ID = E("OIDC_CLIENT_ID", "")
OIDC_SECRET = _secret_env("OIDC_CLIENT_SECRET")
OIDC_NAME = E("OIDC_NAME", "your identity provider")
OIDC_SCOPES = E("OIDC_SCOPES", "openid profile email")
OIDC_REDIRECT = E("OIDC_REDIRECT_URL", "")
OIDC_USERS = {x.strip().lower() for x in E("OIDC_ALLOWED_USERS", "").split(",") if x.strip()}
OIDC_GROUPS = {x.strip().lower() for x in E("OIDC_ALLOWED_GROUPS", "").split(",") if x.strip()}
OIDC_CA = E("OIDC_CA_FILE", "")          # extra CA (PEM) for an identity provider with a private certificate
OIDC_ON = bool(OIDC_ISSUER and OIDC_CLIENT_ID)
AUTH_HEADER = E("AUTH_HEADER", "")
TRUSTED = [x.strip() for x in E("TRUSTED_PROXIES", "").split(",") if x.strip()]
AUTH_MODE = "login" if PASSWORD or OIDC_ON else "proxy" if AUTH_HEADER and TRUSTED else "none"
SESSION_DAYS = int(E("SESSION_DAYS", "30"))
COOKIE = "xsdash"
CONTROL_ON = DEMO or (E("CONTROL", "off").lower() in ("on", "1", "true", "yes") and AUTH_MODE != "none")
fails = {}


_MEM_KEY = os.urandom(32)   # used only when STATE_DIR can't be written: sign-in still works, sessions end at restart


def _key():
    p = os.path.join(STATE_DIR, ".secret")
    try:
        with open(p, "rb") as f: return f.read()
    except FileNotFoundError:
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            k = os.urandom(32)
            with open(p, "wb") as f: f.write(k)
            os.chmod(p, 0o600)
            return k
        except OSError: return _MEM_KEY
    except OSError: return _MEM_KEY


def state_problem():
    """Why STATE_DIR can't be written to, or "" when it can."""
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        t = os.path.join(STATE_DIR, ".write-test")
        with open(t, "w") as f: f.write("ok")
        os.remove(t)
        return ""
    except OSError as e: return "%s: %s" % (type(e).__name__, e)


def state_fix():
    uid, gid = os.getuid(), os.getgid()
    return ("The dashboard runs as user %d:%d and needs to write its upload history, tracker settings and sign-in key there. "
            "Make the folder you mounted at %s writable for that user, for example on the host: chown -R %d:%d /path/to/that/folder "
            "(on Unraid: chown -R 99:100 /mnt/user/appdata/crossseed-dashboard), then restart the container. "
            "The dash-state volume in the example compose file needs nothing." % (uid, gid, STATE_DIR, uid, gid))


def _b64(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s): return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _binding(method):
    # changing the password (or the OIDC client) changes this, which signs everyone out
    src = PASSWORD if method == "pw" else OIDC_ISSUER + "|" + OIDC_CLIENT_ID
    return hashlib.sha256(src.encode()).hexdigest()


def make_cookie(user, method):
    exp = str(int(time.time() + SESSION_DAYS * 86400))
    u = _b64(user.encode())
    sig = hmac.new(_key(), "|".join((exp, u, method, _binding(method))).encode(), "sha256").hexdigest()
    return ".".join((exp, u, method, sig))


def cookie_user(handler):
    for part in (handler.headers.get("Cookie") or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k != COOKIE: continue
        bits = v.split(".")
        if len(bits) != 4: return ""
        exp, u, method, sig = bits
        if method not in ("pw", "oidc") or (method == "pw" and not PASSWORD) or (method == "oidc" and not OIDC_ON): return ""
        good = hmac.new(_key(), "|".join((exp, u, method, _binding(method))).encode(), "sha256").hexdigest()
        if exp.isdigit() and int(exp) > time.time() and hmac.compare_digest(sig, good):
            try: return _unb64(u).decode()[:100]
            except Exception: return ""
        return ""
    return ""


def session_header(handler, user, method):
    secure = "; Secure" if (handler.headers.get("X-Forwarded-Proto") == "https" or E("COOKIE_SECURE") == "1") else ""
    # Lax, not Strict: the OIDC callback arrives as a redirect from another site. Changes are still
    # protected by the Origin check and the X-Requested-With header.
    return ("Set-Cookie", "%s=%s; Max-Age=%d; Path=/; HttpOnly; SameSite=Lax%s" % (COOKIE, make_cookie(user, method), SESSION_DAYS * 86400, secure))


def _trusted_ips():
    ips = set()
    for t in TRUSTED:
        try:
            if "/" in t: ips.add(ipaddress.ip_network(t, strict=False)); continue
            ipaddress.ip_address(t); ips.add(ipaddress.ip_network(t + "/32" if ":" not in t else t + "/128"))
        except ValueError:
            try:
                for a in {x[4][0] for x in socket.getaddrinfo(t, None)}: ips.add(ipaddress.ip_network(a + ("/32" if ":" not in a else "/128")))
            except OSError: pass
    return ips


def _parse_ip(s):
    """An address from a header or socket, or None. Accepts 1.2.3.4, 1.2.3.4:567, [::1]:567 and ::ffff:1.2.3.4."""
    s = (s or "").strip().strip('"')
    if s.startswith("[") and "]" in s: s = s[1:s.index("]")]
    elif s.count(":") == 1: s = s.split(":")[0]
    try: ip = ipaddress.ip_address(s.split("%")[0])
    except ValueError: return None
    return getattr(ip, "ipv4_mapped", None) or ip


def client_ip(handler):
    """The visitor's address, for the login lockout.

    Normally the address that connected to us. When that address is one of TRUSTED_PROXIES, the visitor's
    real address is read from X-Forwarded-For instead: walking from the right (the entry the proxy added),
    skip our own trusted proxies and take the first address that isn't one. Entries further left were
    written by the visitor's side and can be made up, so they're never used while an untrusted entry is
    to their right."""
    peer = _parse_ip(handler.client_address[0])
    if peer is None: return handler.client_address[0]
    if not TRUSTED: return str(peer)
    nets = _trusted_ips()
    trusted = lambda ip: any(ip.version == n.version and ip in n for n in nets)
    if not trusted(peer): return str(peer)
    chain = [x for h in (handler.headers.get_all("X-Forwarded-For") or []) for x in h.split(",") if x.strip()]
    ip = peer
    for entry in reversed(chain):
        hop = _parse_ip(entry)
        if hop is None: break             # garbage (or "unknown"): stop at the last address we could trust
        ip = hop
        if not trusted(hop): break
    return str(ip)


def who(handler):
    """The signed-in user's name, '' if not signed in."""
    if AUTH_MODE == "login": return cookie_user(handler)
    if AUTH_MODE == "proxy":
        try: ip = ipaddress.ip_address(handler.client_address[0])
        except ValueError: return ""
        if not any(ip in n for n in _trusted_ips()): return ""
        return (handler.headers.get(AUTH_HEADER) or "").strip()[:100]
    return "demo" if DEMO else ""


# ---------------------------------------------------------------- OIDC
_oidc = {"conf": None, "t": 0}
_pending = {}   # state -> (nonce, verifier, created)


def _ssl():
    import ssl
    ctx = ssl.create_default_context()
    if OIDC_CA: ctx.load_verify_locations(OIDC_CA)
    return ctx


def _fetch(url, data=None, headers=None):
    if not url.startswith("https://") and E("OIDC_ALLOW_HTTP") != "1":
        raise RuntimeError("the identity provider must use https (set OIDC_ALLOW_HTTP=1 only for testing)")
    req = urllib.request.Request(url, data=data, headers=dict({"Accept": "application/json", "User-Agent": "crossseed-dashboard"}, **(headers or {})))
    with urllib.request.urlopen(req, timeout=15, context=_ssl() if url.startswith("https://") else None) as r:
        return json.loads(r.read())


def oidc_conf():
    if _oidc["conf"] and time.time() - _oidc["t"] < 3600: return _oidc["conf"]
    c = _fetch(OIDC_ISSUER + "/.well-known/openid-configuration")
    if c.get("issuer", "").rstrip("/") != OIDC_ISSUER:
        raise RuntimeError("the provider says its issuer is %r, not OIDC_ISSUER %r" % (c.get("issuer"), OIDC_ISSUER))
    _oidc.update(conf=c, t=time.time())
    return c


def redirect_uri(handler):
    if OIDC_REDIRECT: return OIDC_REDIRECT
    if ORIGIN: return ORIGIN + "/oidc/callback"
    proto = handler.headers.get("X-Forwarded-Proto") or "http"
    host = (handler.headers.get("X-Forwarded-Host") or handler.headers.get("Host") or "").split(",")[0].strip()
    return "%s://%s/oidc/callback" % (proto, host)


def oidc_start(handler):
    c = oidc_conf()
    now = time.time()
    for k in [k for k, v in _pending.items() if now - v[2] > 600]: _pending.pop(k, None)
    if len(_pending) > 500: raise RuntimeError("too many sign-ins in progress")
    state, nonce, verifier = _b64(os.urandom(24)), _b64(os.urandom(24)), _b64(os.urandom(48))
    _pending[state] = (nonce, verifier, now)
    q = urllib.parse.urlencode({"response_type": "code", "client_id": OIDC_CLIENT_ID, "redirect_uri": redirect_uri(handler),
                                "scope": OIDC_SCOPES, "state": state, "nonce": nonce,
                                "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256"})
    ep = c["authorization_endpoint"]
    return ep + ("&" if "?" in ep else "?") + q, state


def oidc_finish(handler, params, state_cookie):
    """Returns the user name, or raises ValueError with something to show on the login page."""
    if params.get("error"): raise ValueError("%s said: %s" % (OIDC_NAME, params.get("error_description") or params["error"]))
    state, code = params.get("state", ""), params.get("code", "")
    p = _pending.pop(state, None)
    if not state or not p or not hmac.compare_digest(state, state_cookie or "") or time.time() - p[2] > 600:
        raise ValueError("that sign-in link expired or was opened in another browser; try again")
    nonce, verifier, _ = p
    c = oidc_conf()
    body = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(handler), "code_verifier": verifier}
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    methods = c.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    if "client_secret_basic" in methods:
        headers["Authorization"] = "Basic " + base64.b64encode(("%s:%s" % (urllib.parse.quote(OIDC_CLIENT_ID, safe=""), urllib.parse.quote(OIDC_SECRET, safe=""))).encode()).decode()
    else:
        body.update(client_id=OIDC_CLIENT_ID, client_secret=OIDC_SECRET)
    try: tok = _fetch(c["token_endpoint"], urllib.parse.urlencode(body).encode(), headers)
    except urllib.error.HTTPError as e:
        raise ValueError("%s refused the sign-in (HTTP %d). Check the client ID, secret and redirect URL." % (OIDC_NAME, e.code))
    # The ID token came straight from the token endpoint over TLS, which OIDC Core 3.1.3.7 accepts
    # in place of checking its signature. Its claims are still checked.
    try: claims = json.loads(_unb64(tok["id_token"].split(".")[1]))
    except Exception: raise ValueError("%s didn't return a usable ID token" % OIDC_NAME)
    aud = claims.get("aud"); aud = aud if isinstance(aud, list) else [aud]
    if str(claims.get("iss", "")).rstrip("/") != OIDC_ISSUER or OIDC_CLIENT_ID not in aud or claims.get("nonce") != nonce \
            or not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < time.time() - 60:
        raise ValueError("the ID token from %s didn't check out (issuer, audience, nonce or expiry)" % OIDC_NAME)
    info = dict(claims)
    if c.get("userinfo_endpoint") and tok.get("access_token"):
        try: info.update(_fetch(c["userinfo_endpoint"], headers={"Authorization": "Bearer " + tok["access_token"]}))
        except Exception as e: print("oidc userinfo failed:", type(e).__name__, flush=True)
    if info.get("sub") != claims.get("sub"): raise ValueError("%s returned mismatched user info" % OIDC_NAME)
    user = str(info.get("preferred_username") or info.get("email") or info.get("sub"))[:100]
    names = {str(info.get(k) or "").lower() for k in ("preferred_username", "email", "sub")} - {""}
    groups = info.get("groups") or []
    groups = {str(g.get("name") if isinstance(g, dict) else g).lower() for g in (groups if isinstance(groups, list) else [groups])}
    if (OIDC_USERS or OIDC_GROUPS) and not (names & OIDC_USERS or groups & OIDC_GROUPS):
        print("oidc: %s isn't in OIDC_ALLOWED_USERS/GROUPS" % user, flush=True)
        raise ValueError("%s isn't allowed to use this dashboard" % user)
    return user


# ---------------------------------------------------------------- tracker editor (the page's own trackers.json)
HOST_RX = re.compile(r"^(?=.{3,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$")


def _num(v, lo, hi, what, host):
    if v in (None, ""): return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise ValueError("%s: %s must be a number from %s to %s" % (host, what, lo, hi))
    return v


def clean_trackers(body):
    """Validate the editor's payload into trackers.json form. Raises ValueError with a readable message."""
    t = body.get("trackers") if isinstance(body, dict) else None
    if not isinstance(t, dict) or len(t) > 200: raise ValueError("expected a list of up to 200 trackers")
    out = {}
    for host, v in t.items():
        host = str(host).strip().lower()
        if not HOST_RX.match(host): raise ValueError("%r isn't a domain like example.org" % host)
        if host in out: raise ValueError("%s is listed twice" % host)
        if not isinstance(v, dict): raise ValueError("%s: bad entry" % host)
        e = {}
        name = str(v.get("name") or "").strip()
        if len(name) > 40: raise ValueError("%s: the name can be up to 40 characters" % host)
        if name: e["name"] = name
        al = v.get("aliases") or []
        if isinstance(al, str): al = [a for a in re.split(r"[\s,]+", al) if a]
        if not isinstance(al, list) or len(al) > 10: raise ValueError("%s: up to 10 other domains" % host)
        al = [str(a).strip().lower() for a in al]
        for a in al:
            if not HOST_RX.match(a): raise ValueError("%s: %r isn't a domain" % (host, a))
        if al: e["aliases"] = al
        for k, lo, hi, what in (("seed_days", 0, 365, "seed days"), ("ratio", 0, 20, "ratio"), ("ratio_floor", 0, 10, "ratio floor")):
            n = _num(v.get(k), lo, hi, what, host)
            if n: e[k] = n
        f = v.get("formula") or ""
        if f == "avistaz": f = "size"      # old name
        if f not in ("", "size"): raise ValueError("%s: unknown seed-time formula" % host)
        if f: e["formula"] = f
        if v.get("bonus_points") is True: e["bonus_points"] = True
        notes = str(v.get("notes") or "").strip()
        if len(notes) > 300: raise ValueError("%s: notes can be up to 300 characters" % host)
        if notes: e["notes"] = notes
        out[host] = e
    return {"trackers": dict(sorted(out.items()))}


def save_trackers(raw):
    global ALIAS, PRETTY, RULES, FLOORS
    os.makedirs(STATE_DIR, exist_ok=True)
    p = os.path.join(STATE_DIR, "trackers.json")
    if os.path.exists(p):
        try: os.replace(p, p + ".bak")   # one step of undo
        except OSError: pass
    tmp = p + ".tmp"
    with open(tmp, "w") as f: json.dump(raw, f, indent=2)
    os.replace(tmp, p)
    ALIAS, PRETTY, RULES, FLOORS = load_trackers()
    with clock: cache["v"] = None     # rebuild the page data with the new names and rules


def trackers_status(handler):
    seen = []
    try:
        d = json.loads(data())
        seen = sorted({x["host"] for x in d.get("trackers", []) if x.get("host")} |
                      {x["host"] for x in (d.get("search") or {}).get("by_tracker", []) if x.get("host")})
    except Exception: pass
    return json.dumps({"trackers": trackers_raw().get("trackers") or {}, "seen": seen,
                       "editable": bool(who(handler)) and (AUTH_MODE != "none" or DEMO),
                       "source": "page" if trackers_path() != TRACKERS_FILE else ("file" if os.path.exists(TRACKERS_FILE) else "none")}).encode()


# ---------------------------------------------------------------- settings and tasks (via crossseed-ctl)
CTL_DIR = os.path.join(STATE_DIR, "ctl")
QUEUE_DIR = os.path.join(STATE_DIR, "queue")
ORIGIN = E("PUBLIC_ORIGIN", "").rstrip("/")   # optional; otherwise the Origin header must match the Host header
KINDS = {"settings", "job", "webhook", "backfill", "stop-backfill", "restart", "retry-remove"}
lib_cache = {"t": 0, "v": []}
last_post = {"t": 0}


def library():
    """Films and shows cross-seed knows from your library (its dataDirs), for the "search one title" picker."""
    if time.time() - lib_cache["t"] < 600: return lib_cache["v"]
    c = ro(CS_DB)
    try: rows = c.execute("SELECT path, title FROM data ORDER BY title").fetchall()
    finally: c.close()
    seen, out = set(), []
    for p, title in rows:
        p = (p or "").rstrip("/")
        if not p.startswith("/"): continue
        d = next((d for d in DATA_DIRS if p.startswith(d + "/")), None)
        top = d + "/" + p[len(d) + 1:].split("/", 1)[0] if d else p     # collapse Show/Season/... to the show folder
        if top in seen: continue
        seen.add(top)
        tv = re.search(r"/(tv|shows?|series)(/|$)", top, re.I) or re.search(r"\bS\d{1,2}(E\d{1,3})?\b", top, re.I)
        out.append({"path": top, "name": top.split("/")[-1], "kind": "tv" if tv else "movie"})
    lib_cache.update(t=time.time(), v=out)
    return out


def ctl_status():
    if DEMO: return json.dumps(demo.ctl()).encode()
    if not CONTROL_ON: return json.dumps({"missing": True, "control": False}).encode()
    try:
        with open(os.path.join(CTL_DIR, "status.json")) as f: st = json.load(f)
    except FileNotFoundError:
        st = {"missing": True}
    except Exception as e:
        st = {"error": type(e).__name__}
    st["helper_age"] = time.time() - st["updated"] if st.get("updated") else None
    try: st["library"] = library()
    except Exception as e: st["library"] = []; st["library_error"] = type(e).__name__
    return json.dumps(st).encode()


def queue_request(body, user):
    if not isinstance(body, dict) or body.get("kind") not in KINDS: raise ValueError("unknown request")
    if len(json.dumps(body)) > 20000: raise ValueError("request too big")
    if time.time() - last_post["t"] < 2: raise ValueError("slow down a little")
    last_post["t"] = time.time()
    rid = "%d-%s" % (time.time() * 1000, os.urandom(3).hex())
    body = dict(body, id=rid, user=user, at=time.time())
    os.makedirs(QUEUE_DIR, exist_ok=True)
    tmp = os.path.join(QUEUE_DIR, ".%s.tmp" % rid)
    with open(tmp, "w") as f: json.dump(body, f)
    os.chmod(tmp, 0o640)
    os.replace(tmp, os.path.join(QUEUE_DIR, rid + ".json"))
    return rid


# ---------------------------------------------------------------- web
TYPES = {".html": "text/html; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml", ".js": "text/javascript", ".css": "text/css"}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, code, body, ctype, cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache); self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin"); self.send_header("X-Frame-Options", "DENY")
        self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/healthz": return self.send(200, b"ok", "text/plain")
            icon = {"/favicon.svg": "favicon.svg", "/favicon.ico": "favicon.png", "/favicon.png": "favicon.png",
                    "/apple-touch-icon.png": "favicon.png", "/apple-touch-icon-precomposed.png": "favicon.png"}.get(path)
            if icon: return self.static(icon)
            if path == "/login": return self.static("login.html")
            if path == "/logout":
                return self.redirect("login", [("Set-Cookie", "%s=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax" % COOKIE)])
            if path == "/api/auth-info":
                return self.send(200, json.dumps({"password": bool(PASSWORD), "oidc": OIDC_ON, "oidc_name": OIDC_NAME}).encode(), "application/json")
            if path == "/oidc/login":
                if not OIDC_ON: return self.send(404, b"OIDC isn't set up", "text/plain")
                try: url, state = oidc_start(self)
                except Exception as e:
                    print("oidc start failed:", type(e).__name__, e, flush=True)
                    return self.redirect("../login?error=" + urllib.parse.quote("Couldn't reach %s (%s)" % (OIDC_NAME, type(e).__name__)))
                secure = "; Secure" if (self.headers.get("X-Forwarded-Proto") == "https" or E("COOKIE_SECURE") == "1") else ""
                return self.redirect(url, [("Set-Cookie", "xsdash_oidc=%s; Max-Age=600; Path=/; HttpOnly; SameSite=Lax%s" % (state, secure))])
            if path == "/oidc/callback":
                if not OIDC_ON: return self.send(404, b"OIDC isn't set up", "text/plain")
                params = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
                sc = next((p.strip().partition("=")[2] for p in (self.headers.get("Cookie") or "").split(";") if p.strip().startswith("xsdash_oidc=")), "")
                clear = ("Set-Cookie", "xsdash_oidc=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax")
                try: user = oidc_finish(self, params, sc)
                except ValueError as e: return self.redirect("../login?error=" + urllib.parse.quote(str(e)[:300]), [clear])
                except Exception as e:
                    print("oidc callback failed:", type(e).__name__, e, flush=True)
                    return self.redirect("../login?error=" + urllib.parse.quote("Sign-in failed (%s)" % type(e).__name__), [clear])
                print("signed in with OIDC:", user, flush=True)
                return self.redirect("../", [clear, session_header(self, user, "oidc")])
            if AUTH_MODE != "none" and not who(self):
                if path.startswith("/api/"): return self.send(401, b'{"error":"sign in first"}', "application/json")
                if AUTH_MODE == "login":
                    self.send_response(303); self.send_header("Location", "login"); self.send_header("Content-Length", "0"); return self.end_headers()
                return self.send(403, b"not signed in (check AUTH_HEADER and TRUSTED_PROXIES)", "text/plain")
            if path == "/api/data": return self.send(200, data(), "application/json")
            if path == "/api/ctl": return self.send(200, ctl_status(), "application/json")
            if path == "/api/trackers": return self.send(200, trackers_status(self), "application/json")
            name = {"/": "index.html", "/index.html": "index.html"}.get(path)
            if not name: return self.send(404, b"not found", "text/plain")
            return self.static(name)
        except Exception as e:
            print("request error:", path, type(e).__name__, e, flush=True)
            self.send(500, json.dumps({"error": type(e).__name__}).encode(), "application/json")

    def redirect(self, location, headers=()):
        self.send_response(303); self.send_header("Location", location)
        for k, v in headers: self.send_header(k, v)
        self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", "0"); self.end_headers()

    def static(self, name):
        try:
            with open(os.path.join(STATIC, name), "rb") as f: body = f.read()
            self.send(200, body, TYPES[os.path.splitext(name)[1]], "no-store" if name.endswith(".html") else "max-age=86400")
        except FileNotFoundError:
            self.send(404, b"not found", "text/plain")


def _post(self):
    path = urllib.parse.urlparse(self.path).path
    j = lambda code, obj: self.send(code, json.dumps(obj).encode(), "application/json")
    if path == "/login": return login(self)
    if path == "/api/trackers": return post_trackers(self, j)
    if path != "/api/ctl": return j(404, {"error": "not found"})
    # 1) signed in, 2) same-site browser request (CSRF): Origin must match, custom header, JSON body
    user = who(self)
    if not CONTROL_ON: return j(403, {"error": "settings and tasks are turned off (CONTROL=off)"})
    if not user: return j(403, {"error": "sign in first"})
    if not same_origin(self) or self.headers.get("X-Requested-With") != "crossseed-dash" or "application/json" not in (self.headers.get("Content-Type") or ""):
        return j(403, {"error": "bad request origin"})
    if DEMO:
        try: body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 20000)) or b"{}")
        except ValueError: body = None
        if not isinstance(body, dict) or body.get("kind") not in KINDS: return j(400, {"error": "unknown request"})
        return j(202, {"id": demo.queue(body)})
    try:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 20000: return j(413, {"error": "too big"})
        body = json.loads(self.rfile.read(n) or b"{}")
        rid = queue_request(body, user)
        print("queued", rid, body.get("kind"), "by", user, flush=True)
        return j(202, {"id": rid})
    except ValueError as e: return j(400, {"error": str(e)})
    except Exception as e:
        print("post error:", type(e).__name__, e, flush=True)
        return j(500, {"error": type(e).__name__})


def post_trackers(handler, j):
    # tracker names and rules are the dashboard's own data (no keys), so this needs a sign-in but not CONTROL
    if not who(handler) or (AUTH_MODE == "none" and not DEMO): return j(403, {"error": "set up a sign-in to edit trackers here (or edit trackers.json)"})
    if not same_origin(handler) or handler.headers.get("X-Requested-With") != "crossseed-dash" or "application/json" not in (handler.headers.get("Content-Type") or ""):
        return j(403, {"error": "bad request origin"})
    try:
        n = int(handler.headers.get("Content-Length") or 0)
        if n > 100000: return j(413, {"error": "too big"})
        raw = clean_trackers(json.loads(handler.rfile.read(n) or b"{}"))
        save_trackers(raw)
        print("trackers saved by", who(handler), "(%d)" % len(raw["trackers"]), flush=True)
        return j(200, {"ok": True, "count": len(raw["trackers"])})
    except ValueError as e: return j(400, {"error": str(e)})


def same_origin(handler):
    origin = handler.headers.get("Origin")
    if not origin: return True    # same-origin fetch without Origin (old browsers); the custom header still blocks forms
    if ORIGIN: return origin.rstrip("/") == ORIGIN
    return (urllib.parse.urlparse(origin).netloc or "").lower() == (handler.headers.get("X-Forwarded-Host") or handler.headers.get("Host") or "").split(",")[0].strip().lower()


def login(handler):
    j = lambda code, obj, extra=(): (handler.send_response(code), [handler.send_header(k, v) for k, v in extra],
                                     handler.send_header("Content-Type", "application/json"), handler.send_header("Content-Length", str(len(json.dumps(obj)))),
                                     handler.end_headers(), handler.wfile.write(json.dumps(obj).encode()))
    if not PASSWORD: return j(404, {"error": "password sign-in is off"})
    if not same_origin(handler): return j(403, {"error": "bad request origin"})
    ip = client_ip(handler)
    f = fails.get(ip, [0, 0])
    if f[0] >= 5 and time.time() - f[1] < 300: return j(429, {"error": "too many tries, wait 5 minutes"})
    try:
        n = int(handler.headers.get("Content-Length") or 0)
        body = json.loads(handler.rfile.read(min(n, 2000)) or b"{}")
        if not isinstance(body, dict): raise ValueError
    except ValueError: return j(400, {"error": "bad request"})
    if hmac.compare_digest(hashlib.sha256(str(body.get("password", "")).encode()).digest(), hashlib.sha256(PASSWORD.encode()).digest()):
        fails.pop(ip, None)
        return j(200, {"ok": True}, [session_header(handler, "admin", "pw")])
    if len(fails) > 10000:   # forget old entries so many addresses can't fill memory
        for k in [k for k, v in list(fails.items()) if time.time() - v[1] >= 300]: fails.pop(k, None)
    fails[ip] = [f[0] + 1 if time.time() - f[1] < 300 else 1, time.time()]
    time.sleep(1)
    return j(401, {"error": "wrong password"})


def _post_safe(self):
    try: return _post(self)
    except Exception as e:   # never drop the connection without an answer
        print("post error:", urllib.parse.urlparse(self.path).path, type(e).__name__, e, flush=True)
        try: self.send(500, json.dumps({"error": type(e).__name__}).encode(), "application/json")
        except Exception: pass


H.do_POST = _post_safe


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


if DEMO:
    import tempfile
    STATE_DIR = tempfile.mkdtemp(prefix="xsdash-state-")   # demo never writes to the real state folder
    import demo


if __name__ == "__main__":
    if not DEMO: threading.Thread(target=snapshotter, daemon=True).start()
    if UPDATE_CHECK: threading.Thread(target=update_checker, daemon=True).start()
    print("crossseed-dash %s listening on %d%s" % (VERSION, PORT, " (DEMO data)" if DEMO else ""), flush=True)
    print("sign-in: %s; settings and tasks: %s" % ({"login": " + ".join(x for x in ("password" if PASSWORD else "", "OIDC (%s)" % OIDC_ISSUER if OIDC_ON else "") if x), "proxy": "header %s from %s" % (AUTH_HEADER, ", ".join(TRUSTED)),
                                                    "none": "NONE"}[AUTH_MODE], "on" if CONTROL_ON else "off"), flush=True)
    print("update check: %s" % ("once a day, from GitHub releases (UPDATE_CHECK=off to stop it)" if UPDATE_CHECK else "off"), flush=True)
    if PASSWORD and TRUSTED:
        print("password lockout: visitor address read from X-Forwarded-For on requests from %s" % ", ".join(TRUSTED), flush=True)
    if not DEMO and state_problem():
        print("WARNING: can't write to %s (%s). %s" % (STATE_DIR, state_problem(), state_fix()), flush=True)
    if PASSWORD in EXAMPLE_PASSWORDS and not DEMO:
        print("WARNING: DASH_PASSWORD is still the example password from the compose file. Change it to your own.", flush=True)
    if AUTH_MODE == "none" and not DEMO:
        print("WARNING: no sign-in is configured. Anyone who can reach port %d sees your torrent list. Set DASH_PASSWORD, "
              "OIDC_ISSUER + OIDC_CLIENT_ID + OIDC_CLIENT_SECRET, or AUTH_HEADER + TRUSTED_PROXIES." % PORT, flush=True)
        if E("CONTROL", "off").lower() in ("on", "1", "true", "yes"):
            print("WARNING: CONTROL=on was ignored because no sign-in is configured.", flush=True)
    Server(("0.0.0.0", PORT), H).serve_forever()
