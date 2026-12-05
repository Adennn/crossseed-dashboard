"""Demo mode (DEMO=1): made-up torrents, trackers and cross-seed history, so the page can be tried
(and screenshotted) without qBittorrent or cross-seed. Every tracker is a fictional *.example domain.

It builds a throwaway cross-seed.db, log files and snapshot history in a temp folder, swaps in a fake
qBittorrent client, then runs the real app code over them. Nothing is ever changed anywhere.
"""
import hashlib, importlib.util, json, os, random, sqlite3, sys, tempfile, threading, time

app = sys.modules["__main__"]
HERE = os.path.dirname(os.path.abspath(__file__))
rnd = random.Random(7)
_lock = threading.Lock()
_ready = False
_hist = []

TRACKERS = [("alphabits.example", "AlphaBits"), ("bluemoon.example", "BlueMoon"),
            ("cinevault.example", "CineVault"), ("retroreel.example", "RetroReel")]
FILMS = ["Big.Buck.Bunny.2008", "Sintel.2010", "Tears.of.Steel.2012", "Elephants.Dream.2006", "Cosmos.Laundromat.2015",
         "Spring.2019", "Agent.327.Operation.Barbershop.2017", "Night.of.the.Living.Dead.1968", "Nosferatu.1922", "Metropolis.1927",
         "The.General.1926", "His.Girl.Friday.1940", "Charade.1963", "Plan.9.from.Outer.Space.1959", "Detour.1945",
         "The.Little.Shop.of.Horrors.1960", "Carnival.of.Souls.1962", "The.Kid.1921", "Safety.Last.1923", "Sherlock.Jr.1924",
         "The.Phantom.of.the.Opera.1925", "Steamboat.Bill.Jr.1928", "The.Last.Man.on.Earth.1964", "Royal.Wedding.1951"]
SHOWS = ["Flash.Gordon.S01", "Dragnet.S03", "One.Step.Beyond.S02", "The.Cisco.Kid.S01", "Bonanza.S01", "Captain.Video.S01"]
TAGS = ["1080p.BluRay.x264-DEMO", "2160p.WEB-DL.DDP5.1.HEVC-SAMPLE", "720p.BluRay.x264-OPEN", "1080p.WEB-DL.AAC2.0.H.264-PD",
        "1080p.BluRay.REMUX.AVC.FLAC-DEMO", "1080p.WEBRip.x265-SAMPLE", "DVDRip.x264-OLD"]


def _h(s): return hashlib.sha1(s.encode()).hexdigest()


def _setup():
    global _ready, TORRENTS
    d = app.STATE_DIR    # app.py already points this at a temp folder in demo mode (it also holds the sign-in key)
    os.makedirs(os.path.join(d, "logs"), exist_ok=True)
    app.STATE = os.path.join(d, "crossseed-dash.db")
    app.CS_DIR = d
    app.CS_DB = os.path.join(d, "cross-seed.db")
    app.LOGS = os.path.join(d, "logs")
    app.LINK_DIRS = ["/data/cross-seed"]
    app.DATA_DIRS = ["/data/movies", "/data/tv"]
    app.TRACKERS_FILE = os.path.join(HERE, "trackers.example.json")
    app.ALIAS, app.PRETTY, app.RULES, app.FLOORS = app.load_trackers()
    now = time.time()

    # ---- torrents: your own grabs plus cross-seeds of the same files on other trackers
    TORRENTS = []
    items = [(f, "movie") for f in FILMS] + [(s, "tv") for s in SHOWS]
    for i, (title, kind) in enumerate(items):
        tag = TAGS[i % len(TAGS)]
        name = "%s.%s" % (title, tag)
        size = int(rnd.uniform(1.2, 9) * 1e9 if "2160p" not in tag and "REMUX" not in tag else rnd.uniform(14, 38) * 1e9)
        if kind == "tv": size *= 4
        home = TRACKERS[i % len(TRACKERS)]
        added = now - rnd.uniform(40, 120) * 86400
        TORRENTS.append(_torrent(name, home[0], size, added, xs=False, now=now))
        others = [t for t in TRACKERS if t != home]
        for t in rnd.sample(others, rnd.choice([0, 1, 1, 2, 2, 3])):
            a = now - rnd.uniform(0.2, 45) * 86400
            TORRENTS.append(_torrent(name, t[0], size, a, xs=True, now=now, indexer=t[1]))

    # ---- our own snapshot history (every 30 min, back to when each torrent was added)
    c = sqlite3.connect(app.STATE)
    c.executescript("""CREATE TABLE snaps(hash TEXT, ts REAL, uploaded INTEGER); CREATE INDEX snaps_hash ON snaps(hash, ts);
      CREATE TABLE torrents(hash TEXT PRIMARY KEY, name TEXT, tracker TEXT, xseed INTEGER, added REAL, size INTEGER, last_seen REAL);""")
    start = now - 45 * 86400
    for t in TORRENTS:
        ts, up, rows = max(start, t["added_on"]), 0, []
        total = t["uploaded"]
        steps = max(1, int((now - ts) / 1800))
        weights = [rnd.random() ** 3 * (1.6 if 17 <= time.gmtime(ts + k * 1800).tm_hour % 24 <= 23 else 1) for k in range(steps)]
        wsum = sum(weights) or 1
        for k in range(steps):
            up += total * weights[k] / wsum
            rows.append((t["hash"], ts + k * 1800, int(min(up, total))))
        c.executemany("INSERT INTO snaps VALUES(?,?,?)", rows)
        c.execute("INSERT INTO torrents VALUES(?,?,?,?,?,?,?)", (t["hash"], t["name"], app.tracker_of(t["tracker"]), int(t["xs"]), t["added_on"], t["size"], now))
    c.commit(); c.close()

    # ---- a cross-seed.db with the tables the dashboard reads
    c = sqlite3.connect(app.CS_DB)
    c.executescript("""CREATE TABLE searchee(id INTEGER PRIMARY KEY, name TEXT);
      CREATE TABLE decision(id INTEGER PRIMARY KEY, searchee_id INTEGER, guid TEXT, info_hash TEXT, decision TEXT, first_seen INTEGER, last_seen INTEGER);
      CREATE TABLE indexer(id INTEGER PRIMARY KEY, name TEXT, url TEXT, active INTEGER, status TEXT, trackers TEXT);
      CREATE TABLE timestamp(searchee_id INTEGER, indexer_id INTEGER, first_searched INTEGER, last_searched INTEGER);
      CREATE TABLE job_log(name TEXT, last_run INTEGER);
      CREATE TABLE data(path TEXT, title TEXT);
      CREATE TABLE settings(id INTEGER, apikey TEXT);""")
    for i, (host, nm) in enumerate(TRACKERS, 1):
        c.execute("INSERT INTO indexer VALUES(?,?,?,?,?,?)", (i, nm + " (cross-seed)", "http://prowlarr:9696/%d/api" % i, 1,
                                                              "RATE_LIMITED" if nm == "CineVault" else "", json.dumps(["tracker." + host])))
    for sid, (title, kind) in enumerate(items, 1):
        c.execute("INSERT INTO searchee VALUES(?,?)", (sid, title))
        c.execute("INSERT INTO data VALUES(?,?)", ("/data/%s/%s" % ("movies" if kind == "movie" else "tv", title.replace(".", " ")), title))
        for iid in range(1, len(TRACKERS) + 1):
            c.execute("INSERT INTO timestamp VALUES(?,?,?,?)", (sid, iid, int((now - 60 * 86400) * 1000), int((now - rnd.uniform(0, 9) * 86400) * 1000)))
    did = 0
    for t in TORRENTS:
        if not t["xs"]: continue
        did += 1
        sid = next(k for k, (title, _) in enumerate(items, 1) if t["name"].startswith(title))
        dec = rnd.choice(["MATCH", "MATCH", "MATCH", "MATCH_SIZE_ONLY", "MATCH_PARTIAL"])
        t["_match"] = dec
        c.execute("INSERT INTO decision VALUES(?,?,?,?,?,?,?)", (did, sid, "https://tracker.%s/torrent/%d" % (t["tracker"].split("/")[2].split(".", 1)[1], did),
                                                              t["hash"], dec, int(t["added_on"] * 1000), int(t["added_on"] * 1000)))
    for k in range(120):
        host = rnd.choice(TRACKERS)[0]
        c.execute("INSERT INTO decision(searchee_id, guid, decision, first_seen, last_seen) VALUES(?,?,?,?,?)",
                  (rnd.randint(1, len(items)), "https://tracker.%s/torrent/x%d" % (host, k), rnd.choice(["SIZE_MISMATCH", "RESOLUTION_MISMATCH", "NO_DOWNLOAD_LINK", "RELEASE_GROUP_MISMATCH"]),
                   int((now - rnd.uniform(0, 40) * 86400) * 1000), int(now * 1000)))
    for n, ago in (("rss", 600), ("search", 9 * 3600), ("inject", 1500), ("cleanup", 20 * 3600), ("updateIndexerCaps", 5 * 3600)):
        c.execute("INSERT INTO job_log VALUES(?,?)", (n, int((now - ago) * 1000)))
    c.commit(); c.close()

    # ---- cross-seed logs: finds, RSS scans, injections, a couple of warnings, and a backfill in progress
    days = {}
    for t in TORRENTS:
        if t["xs"] and t["added_on"] > now - 14 * 86400:
            ts = t["added_on"] - 30
            days.setdefault(time.strftime("%Y-%m-%d", time.gmtime(ts)), []).append(
                (ts, "info", "%sFound %s [%s...] on %s (cross-seed) by %s" % ("[rss] " if rnd.random() < .7 else "", t["name"], t["hash"][:8], t["_indexer"], t["_match"])))
    for k in range(14 * 48):
        ts = now - k * 1800
        days.setdefault(time.strftime("%Y-%m-%d", time.gmtime(ts)), []).append((ts, "info", "[rss] RSS scan complete - checked %d new candidates" % rnd.randint(0, 40)))
        if k % 6 == 0:
            n = rnd.randint(0, 3)
            days[time.strftime("%Y-%m-%d", time.gmtime(ts))].append((ts + 60, "info", "[inject] Injected %d/%d torrents, %d existed" % (n, n + 1, 1)))
    for k in range(5):
        ts = now - rnd.uniform(0, 6) * 86400
        days.setdefault(time.strftime("%Y-%m-%d", time.gmtime(ts)), []).append((ts, "warn", "CineVault (cross-seed): rate limited, retrying in 3600 seconds"))
    for k in range(6):   # hourly inject retries: one torrent still downloading, one leftover .torrent
        ts = now - (k + 1) * 3600 + 120
        days.setdefault(time.strftime("%Y-%m-%d", time.gmtime(ts)), []).append(
            (ts, "warn", "[inject] Will not delete /config/cross-seeds/[movie][CineVault (cross-seed)]Example.Film.2024.1080p.WEB-DL.H264-DEMO[0123abcd...].torrent: torrent is incomplete"))
        days[time.strftime("%Y-%m-%d", time.gmtime(ts))].append(
            (ts + 5, "warn", "[inject] Will not delete /config/cross-seeds/Another.Example.Show.S02E05.1080p.WEB.h264-DEMO.torrent: missing metadata from filename"))
    ts = now - 2.5 * 86400
    days.setdefault(time.strftime("%Y-%m-%d", time.gmtime(ts)), []).append((ts, "error", "Failed to reach https://tracker.bluemoon.example/api?apikey=0000 (ETIMEDOUT)"))
    for day, lines in days.items():
        with open(os.path.join(app.LOGS, "info.%s.log" % day), "w") as f:
            for ts, lvl, msg in sorted(lines):
                f.write("%s %s: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts)), lvl, msg))
    bf = os.path.join(app.LOGS, "retroreel-backfill-demo.log")
    with open(bf, "w") as f:
        t0 = now - 3 * 3600
        for k in range(1, 145):
            ts = t0 + k * 75
            f.write("%s info: [search] (%d/%d) Searching for %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts)), k, len(items) * 12, items[k % len(items)][0]))
            if k % 37 == 0:
                f.write("%s info: Found %s [%s...] on RetroReel (cross-seed) by MATCH\n" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts + 5)), items[k % len(items)][0], _h(str(k))[:8]))
    app.QBC = FakeQbit()
    _ready = True


def _torrent(name, host, size, added, xs, now, indexer=None):
    age_d = (now - added) / 86400
    up = int(size * rnd.choice([0, 0.2, 0.6, 1.1, 1.8, 3.5]) * min(1, age_d / 10) * (0.7 if xs else 1.2)) if age_d > 0.5 else 0
    speed = rnd.choice([0, 0, 0, 0, int(rnd.uniform(0.2, 6) * 1e6)])
    tv = ".S0" in name
    root = "/data/cross-seed/%s" % indexer if xs else "/data/downloads/%s" % ("tv" if tv else "movies")
    return {"hash": _h(name + host), "name": name, "tracker": "https://tracker.%s/announce" % host, "size": size,
            "added_on": int(added), "uploaded": up, "downloaded": 0 if xs else size, "upspeed": speed,
            "ratio": up / size if size else 0, "state": "uploading" if speed else "stalledUP", "progress": 1,
            "num_complete": rnd.randint(2, 60), "num_incomplete": rnd.randint(0, 4), "last_activity": int(now - rnd.uniform(0, 5) * 86400),
            "seeding_time": int(now - added), "tags": "cross-seed" if xs else "", "category": "cross-seed-link" if xs else ("tv" if tv else "movies"),
            "save_path": root, "xs": xs, "_indexer": (indexer or "") + " (cross-seed)", "_match": ""}


class FakeQbit:
    def get(self, path):
        if path.startswith("/api/v2/transfer/info"):
            return {"connection_status": "connected", "up_info_speed": sum(t["upspeed"] for t in TORRENTS), "dl_info_speed": 0}
        return [{k: v for k, v in t.items() if not k.startswith("_") and k != "xs"} for t in TORRENTS]


def build():
    with _lock:
        if not _ready: _setup()
    return app.build()


def _catalogue():
    spec = importlib.util.spec_from_file_location("ctl", os.path.join(HERE, "crossseed-ctl.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m.CAT


def ctl():
    with _lock:
        if not _ready: _setup()
    cat = _catalogue()
    cfg = {"delay": 30, "rssCadence": "30 minutes", "searchCadence": "1 day", "excludeRecentSearch": "3 days", "excludeOlder": "2 weeks",
           "matchMode": "partial", "dataDirs": ["/data/movies", "/data/tv"], "linkDirs": ["/data/cross-seed"], "linkType": "hardlink",
           "action": "inject", "seasonFromEpisodes": 1, "blockList": ["category:audiobooks"], "maxDataDepth": 3}
    st = {}
    for k, spec in cat.items():
        if spec["kind"] == "locked":
            v = {"torrentClients": ["qbittorrent · qbittorrent:8080"], "sonarr": ["sonarr:8989"], "radarr": ["radarr:7878"],
                 "notificationWebhookUrls": [], "apiKey": "automatic (from cross-seed's database)", "host": None, "port": None}[k]
            st[k] = {"locked": True, "value": v, "set": bool(v)}
        elif spec["kind"] == "torznab":
            st[k] = {"value": [{"id": i} for i in range(1, len(TRACKERS) + 1)], "set": True}
        else:
            st[k] = {"value": cfg.get(k, spec.get("default")), "set": k in cfg}
    now = time.time()
    return {"updated": now - 4, "helper_age": 4, "rev": "demo", "settings": st, "unknown_keys": [], "catalogue": cat,
            "prowlarr": [{"id": i, "name": nm + " (cross-seed)", "enabled": True, "privacy": "private", "protocol": "torrent", "tags": []}
                         for i, (_, nm) in enumerate(TRACKERS, 1)],
            "daemon": {"up": True, "status": "running", "started": "", "restarts": 0}, "search_running": True,
            "backfill": {"started": now - 3 * 3600, "log": "retroreel-backfill-demo.log", "label": "retroreel", "indexers": [4]},
            "retries": [{"name": "[movie][BlueMoon]Charade.1963.1080p.BluRay.x264-DEMO[%s].torrent" % _h("r")[:8], "size": 48213, "mtime": now - 7200}],
            "pending": 0, "current": None, "library": app.library(),
            "history": _hist[::-1] + [{"id": "d1", "at": now - 86400, "done": now - 86390, "user": "demo", "kind": "job", "what": "Check new releases now", "ok": True, "result": "Demo: the RSS job was queued."}]}


def queue(body):
    rid = "%d-demo" % (time.time() * 1000)
    _hist.append({"id": rid, "at": time.time(), "done": time.time(), "user": "demo", "kind": body.get("kind"),
                  "what": str(body.get("summary") or body.get("kind"))[:200], "ok": True,
                  "result": "Demo mode: nothing was changed. On a real install the helper would apply this."})
    return rid
