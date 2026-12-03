#!/usr/bin/env python3
"""crossseed-ctl: applies cross-seed settings and runs cross-seed tasks for the cross-seed dashboard.

The dashboard itself can't read cross-seed's config.js or reach Docker. It drops request files into
STATE_DIR/queue; this script is the security boundary: it validates every request against a fixed list
of settings and tasks, applies it, and publishes a status file with NO secrets in it (API keys,
passwords and full URLs are never written to STATE_DIR/ctl).

It needs the Docker CLI and access to the Docker engine (docker exec/restart/logs on the cross-seed
container), and read-write access to cross-seed's config folder. Run it either
  - as a sidecar container:   python3 crossseed-ctl.py --loop      (see docker-compose.yml, profile "control")
  - or from cron on the host:  * * * * * flock -n /tmp/crossseed-ctl.lock python3 crossseed-ctl.py
    (each cron run polls for about a minute)

Settings change: back up config.js, write the new one, restart cross-seed, wait for "Your configuration
is valid!". If cross-seed rejects it, the backup goes back and cross-seed is restarted again.
"""
import glob, hashlib, json, os, re, shutil, sqlite3, subprocess, sys, time, urllib.error, urllib.parse, urllib.request

E = os.environ.get
CS_DIR = E("CROSSSEED_CONFIG_DIR", "/cross-seed")          # cross-seed's config folder, as this script sees it
CFG = CS_DIR + "/config.js"
CS_DB = CS_DIR + "/cross-seed.db"
RETRY_DIR = CS_DIR + "/cross-seeds"
DASH = E("STATE_DIR", "/state")                             # the dashboard's state folder (shared with it)
QUEUE = DASH + "/queue"
CTL = DASH + "/ctl"
STATUS = CTL + "/status.json"
HISTORY = CTL + "/history.jsonl"
BF_STATE = CTL + "/backfill-state.json"
REMOVED = CTL + "/removed-retries"
CONTAINER = E("CROSSSEED_CONTAINER", "cross-seed")
IN_CONTAINER = E("CROSSSEED_CONTAINER_CONFIG", "/config")  # the same config folder inside the cross-seed container
EXEC_USER = E("CROSSSEED_EXEC_USER", "")                    # e.g. 1000:1000; empty = the container's own user
CS_URL = E("CROSSSEED_URL", "")                             # e.g. http://cross-seed:2468; default: container name, then its IP
PROWLARR_URL = E("PROWLARR_URL", "")                        # optional; default: the host in your torznab URLs
RUN_FOR = int(E("RUN_FOR", "57"))   # seconds per cron run (ignored with --loop)
POLL = 2
KEEP_BACKUPS = 20

# ------------------------------------------------------------------ setting catalogue (the only keys it will write)
# kind: bool | int | float | enum | dur | str | paths | strlist | torznab | locked
CAT = {
    "torznab":            {"kind": "torznab"},
    "delay":              {"kind": "int", "min": 30, "max": 3600, "default": 30},
    "searchLimit":        {"kind": "int", "min": 1, "max": 100000, "null": True, "default": 400},
    "rssCadence":         {"kind": "dur", "min_ms": 10 * 60e3, "null": True, "default": "30 minutes"},
    "searchCadence":      {"kind": "dur", "min_ms": 86400e3, "null": True, "default": "1 day"},
    "excludeRecentSearch": {"kind": "dur", "null": True, "default": "3 days"},
    "excludeOlder":       {"kind": "dur", "null": True, "default": "2 weeks"},
    "snatchTimeout":      {"kind": "dur", "null": True, "default": "30 seconds"},
    "searchTimeout":      {"kind": "dur", "null": True, "default": "2 minutes"},
    "matchMode":          {"kind": "enum", "options": ["strict", "flexible", "partial"], "default": "flexible"},
    "fuzzySizeThreshold": {"kind": "float", "min": 0.001, "max": 1, "default": 0.02},
    "includeSingleEpisodes": {"kind": "bool", "default": False},
    "includeNonVideos":   {"kind": "bool", "default": False},
    "seasonFromEpisodes": {"kind": "float", "min": 0, "max": 1, "null": True, "default": 1},
    "blockList":          {"kind": "strlist", "default": []},
    "useClientTorrents":  {"kind": "bool", "default": True},
    "dataDirs":           {"kind": "paths", "default": []},
    "maxDataDepth":       {"kind": "int", "min": 1, "max": 10, "default": 2},
    "action":             {"kind": "enum", "options": ["inject", "save"], "default": "inject"},
    "linkDirs":           {"kind": "paths", "default": []},
    "linkType":           {"kind": "enum", "options": ["hardlink", "symlink", "reflink"], "default": "hardlink"},
    "flatLinking":        {"kind": "bool", "default": False},
    "linkCategory":       {"kind": "str", "default": "cross-seed-link"},
    "duplicateCategories": {"kind": "bool", "default": False},
    "skipRecheck":        {"kind": "bool", "default": True},
    "autoResumeMaxDownload": {"kind": "int", "min": 0, "max": 52428800, "default": 52428800},
    "ignoreNonRelevantFilesToResume": {"kind": "bool", "default": False},
    "torrentDir":         {"kind": "path", "null": True, "default": None},
    "outputDir":          {"kind": "path", "null": True, "default": None},
    # secrets or wiring: shown redacted, never written from the dashboard
    "torrentClients": {"kind": "locked"}, "sonarr": {"kind": "locked"}, "radarr": {"kind": "locked"},
    "notificationWebhookUrls": {"kind": "locked"}, "apiKey": {"kind": "locked"}, "host": {"kind": "locked"}, "port": {"kind": "locked"},
}
JOBS = ("rss", "search", "inject", "cleanup", "updateIndexerCaps")
DUR = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|milliseconds?|msecs?|s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?|d|days?|w|weeks?|y|yrs?|years?)\s*$", re.I)
UNIT = {"ms": 1, "s": 1e3, "m": 60e3, "h": 3600e3, "d": 86400e3, "w": 604800e3, "y": 31557600e3}


def dur_ms(s):
    m = DUR.match(str(s))
    if not m: return None
    u = m.group(2).lower()
    key = "ms" if u.startswith("ms") or u.startswith("milli") else u[0]
    return float(m.group(1)) * UNIT[key]


# ------------------------------------------------------------------ helpers
def sh(args, timeout=60, input=None):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=input)


def now(): return time.time()


def dexec(*flags):
    return ["docker", "exec"] + list(flags) + (["-u", EXEC_USER] if EXEC_USER else [])


def log_history(rec):
    os.makedirs(CTL, exist_ok=True)
    with open(HISTORY, "a") as f: f.write(json.dumps(rec) + "\n")


def read_config():
    """The live config as a dict (cross-seed's own node evaluates config.js)."""
    r = sh(dexec() + [CONTAINER, "node", "-e",
            "process.stdout.write(JSON.stringify(require(%s)))" % json.dumps(IN_CONTAINER + "/config.js")])
    if r.returncode: raise RuntimeError("couldn't read config.js (is cross-seed running?)")
    return json.loads(r.stdout)


def config_rev():
    with open(CFG, "rb") as f: b = f.read()
    return hashlib.sha256(b).hexdigest()[:16]


def secrets_of(cfg):
    """Every secret string we know about, so they can be scrubbed from anything we publish."""
    out = set()
    for u in (cfg.get("torznab") or []) + (cfg.get("sonarr") or []) + (cfg.get("radarr") or []) + (cfg.get("notificationWebhookUrls") or []):
        q = urllib.parse.urlparse(str(u))
        for _, v in urllib.parse.parse_qsl(q.query): out.add(v)
        if q.password: out.add(q.password)
        if q.username: out.add(q.username)
    for c in cfg.get("torrentClients") or []:
        q = urllib.parse.urlparse(str(c).split(":", 1)[-1].replace("readonly:", ""))
        if q.password: out.add(q.password)
        if q.username: out.add(q.username)
    if cfg.get("apiKey"): out.add(str(cfg["apiKey"]))
    k = api_key(cfg, quiet=True)
    if k: out.add(k)
    return {s for s in out if s and len(s) >= 4}


SECRETS = set()
URLRX = re.compile(r"https?://[^\s\"'<>)\]]+")


def scrub(text):
    text = str(text)
    for s in SECRETS: text = text.replace(s, "•••")
    text = re.sub(r"(apikey|api_key|passkey|torrent_pass|token|password)=[^&\s\"']+", r"\1=•••", text, flags=re.I)
    return URLRX.sub(lambda m: (urllib.parse.urlparse(m.group(0)).hostname or "link") + (":%s" % urllib.parse.urlparse(m.group(0)).port if urllib.parse.urlparse(m.group(0)).port else ""), text)


def host_only(u):
    s = str(u)
    pre = ""
    m = re.match(r"^(qbittorrent|rtorrent|transmission|deluge):(readonly:)?(.*)$", s)
    if m: pre, s = m.group(1) + (" (read-only)" if m.group(2) else "") + " · ", m.group(3)
    q = urllib.parse.urlparse(s)
    return pre + ((q.hostname or "?") + (":%s" % q.port if q.port else ""))


def api_key(cfg=None, quiet=False):
    if cfg and cfg.get("apiKey"): return str(cfg["apiKey"])
    try:
        c = sqlite3.connect("file:%s?mode=ro" % CS_DB, uri=True, timeout=5)
        try: r = c.execute("SELECT apikey FROM settings WHERE id=0").fetchone()
        finally: c.close()
        return r[0] if r else None
    except Exception:
        if quiet: return None
        raise


def container_ip(name):
    r = sh(["docker", "inspect", name, "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"])
    ips = r.stdout.split()
    return ips[0] if ips else None


def reach(urls, make):
    """Try each base URL in turn (a name only resolves on the same Docker network); return the first answer."""
    last = None
    for base in urls:
        if not base: continue
        try: return make(base.rstrip("/"))
        except urllib.error.HTTPError: raise
        except (urllib.error.URLError, OSError) as e: last = e
    raise RuntimeError("couldn't reach it (%s)" % (scrub(last) if last else "no address"))


def daemon_call(path, body, cfg):
    port = int(cfg.get("port") or 2468)
    ip = container_ip(CONTAINER)
    def make(base):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-Api-Key": api_key(cfg)})
        with urllib.request.urlopen(req, timeout=30) as r: return r.status, r.read().decode(errors="replace")
    try: return reach([CS_URL, "http://%s:%d" % (CONTAINER, port), ip and "http://%s:%d" % (ip, port)], make)
    except urllib.error.HTTPError as e: return e.code, e.read().decode(errors="replace")


PROWLARR_RX = re.compile(r"^(.*)/(\d+)/api/?$")


def prowlarr_parts(u):
    """(base URL, indexer id, api key) if u looks like a Prowlarr torznab URL (.../<id>/api?apikey=...), else None."""
    q = urllib.parse.urlparse(str(u))
    m = PROWLARR_RX.match(q.path or "")
    key = dict(urllib.parse.parse_qsl(q.query)).get("apikey")
    if not m or not key: return None
    return "%s://%s%s" % (q.scheme, q.netloc, m.group(1)), int(m.group(2)), key


def prowlarr_base(cfg):
    for u in cfg.get("torznab") or []:
        p = prowlarr_parts(u)
        if p: return p[0], p[2]
    return None, None


def prowlarr_key(cfg): return prowlarr_base(cfg)[1]


def prowlarr(cfg):
    """Prowlarr's indexers (id, name, privacy, enabled). The URL and key come from the existing torznab URLs."""
    base, key = prowlarr_base(cfg)
    if not key: return None, None
    q = urllib.parse.urlparse(base)
    ip = container_ip(q.hostname) if q.hostname and not q.hostname.replace(".", "").isdigit() else None
    alt = ip and "%s://%s%s%s" % (q.scheme, ip, ":%d" % q.port if q.port else "", q.path)
    def make(b):
        with urllib.request.urlopen(urllib.request.Request(b + "/api/v1/indexer", headers={"X-Api-Key": key}), timeout=15) as r: return json.load(r)
    try: rows = reach([PROWLARR_URL, base, alt], make)
    except Exception: return key, None
    return key, [{"id": x["id"], "name": x.get("name"), "enabled": bool(x.get("enable")), "privacy": x.get("privacy"),
                  "protocol": x.get("protocol"), "tags": x.get("tags") or []} for x in rows if x.get("protocol") == "torrent"]


def torznab_ids(cfg):
    base, _ = prowlarr_base(cfg)
    out = []
    for u in cfg.get("torznab") or []:
        p = prowlarr_parts(u)
        out.append({"id": p[1]} if p and p[0] == base else {"external": host_only(u)})
    return out


def torznab_url(base, i, key): return "%s/%d/api?apikey=%s" % (base, i, key)


def search_running():
    r = sh(["docker", "exec", CONTAINER, "pgrep", "-f", "cross-seed search"])
    return r.returncode == 0 and bool(r.stdout.strip())


def daemon_state():
    r = sh(["docker", "inspect", CONTAINER, "--format", "{{.State.Status}} {{.State.StartedAt}} {{.RestartCount}}"])
    if r.returncode: return {"up": False, "status": "missing"}
    st, started, rc = (r.stdout.split() + ["", "", ""])[:3]
    return {"up": st == "running", "status": st, "started": started, "restarts": int(rc or 0)}


def logs_since(t0):
    r = sh(["docker", "logs", "--since", str(int(t0)), CONTAINER])
    return re.sub(r"\x1b\[[0-9;]*m", "", r.stdout + r.stderr)


def restart_and_verify(timeout=60):
    """Restart cross-seed and wait for its config check. Returns (ok, message lines)."""
    t0 = now() - 1
    r = sh(["docker", "restart", CONTAINER], timeout=90)
    if r.returncode: return False, ["docker restart failed: " + scrub(r.stderr.strip())[:300]]
    while now() - t0 < timeout:
        time.sleep(2)
        out = logs_since(t0)
        if "Your configuration is valid!" in out and "Server is running" in out: return True, []
        bad = [l for l in out.splitlines() if re.search(r"error|invalid|must|expected|Configuration", l, re.I) and "Validating" not in l]
        st = daemon_state()
        if bad and (not st["up"] or "is invalid" in out or "ZodError" in out): return False, [scrub(l)[:300] for l in bad[-8:]]
    out = logs_since(t0)
    return False, [scrub(l)[:300] for l in out.splitlines()[-8:]] or ["cross-seed didn't report a valid config within %d s" % timeout]


# ------------------------------------------------------------------ settings
CODE_RX = re.compile(r"""^\s*["']?([A-Za-z_]\w*)["']?\s*:\s*(require\([^\n]*?\)(?:\.[\w.]+)?)\s*,?\s*(?://.*)?$""", re.M)


def code_keys():
    """Settings whose value is code in config.js, e.g. blockList: require("./list.json"). They are never
    rewritten as plain values (that would freeze them); write_config puts the expression back."""
    try:
        with open(CFG) as f: return dict(CODE_RX.findall(f.read()))
    except OSError: return {}


def validate(changes, cfg, pkey, plist):
    """Returns (new_cfg, list of human-readable changes) or raises ValueError."""
    if not isinstance(changes, dict) or not changes: raise ValueError("no changes")
    new = json.loads(json.dumps(cfg))
    said = []
    for k, v in changes.items():
        spec = CAT.get(k)
        if k in code_keys(): raise ValueError("%s is set by code in config.js (%s), so change it there" % (k, code_keys()[k]))
        if not spec: raise ValueError("%s isn't a setting the dashboard can change" % k)
        kind = spec["kind"]
        if kind == "locked": raise ValueError("%s holds passwords or keys, so it can only be changed in config.js" % k)
        if isinstance(v, dict) and v.get("$default"):
            new.pop(k, None); said.append("%s → default" % k); continue
        if v is None:
            if not spec.get("null"): raise ValueError("%s can't be empty" % k)
        elif kind == "bool":
            if not isinstance(v, bool): raise ValueError("%s must be on or off" % k)
        elif kind == "int":
            if not isinstance(v, int) or isinstance(v, bool) or not spec["min"] <= v <= spec["max"]:
                raise ValueError("%s must be a whole number from %s to %s" % (k, spec["min"], spec["max"]))
        elif kind == "float":
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not spec["min"] <= v <= spec["max"]:
                raise ValueError("%s must be a number from %s to %s" % (k, spec["min"], spec["max"]))
        elif kind == "enum":
            if v not in spec["options"]: raise ValueError("%s must be one of %s" % (k, ", ".join(spec["options"])))
        elif kind == "dur":
            ms = dur_ms(v)
            if ms is None: raise ValueError('%s must be a length of time like "30 minutes" or "2 weeks"' % k)
            if ms < spec.get("min_ms", 0): raise ValueError("%s is below cross-seed's minimum" % k)
        elif kind == "str":
            if not isinstance(v, str) or not 0 < len(v) <= 100 or not re.match(r"^[\w .\-]+$", v): raise ValueError("%s: letters, numbers, spaces, dots and dashes only" % k)
        elif kind in ("paths", "path"):
            items = v if kind == "paths" else [v]
            if not isinstance(items, list) or len(items) > 20: raise ValueError("%s must be a list of folders" % k)
            for p in items:
                if not isinstance(p, str) or not p.startswith("/") or ".." in p or len(p) > 300: raise ValueError("%s: %r isn't an absolute folder path" % (k, p))
                if sh(dexec() + [CONTAINER, "test", "-d", p]).returncode:
                    raise ValueError("%s: %s doesn't exist inside the cross-seed container" % (k, p))
        elif kind == "strlist":
            if not isinstance(v, list) or len(v) > 200 or any(not isinstance(x, str) or not 0 < len(x) <= 300 for x in v):
                raise ValueError("%s must be a list of text entries" % k)
        elif kind == "torznab":
            if not isinstance(v, list) or not v: raise ValueError("pick at least one indexer")
            base, _ = prowlarr_base(cfg)
            if not pkey or not base: raise ValueError("couldn't find a Prowlarr URL and key in the current torznab list")
            known = {p["id"] for p in plist or []}
            urls, keep_ext = [], [u for u in cfg.get("torznab") or [] if not ((prowlarr_parts(u) or [None])[0] == base)]
            for i in v:
                if not isinstance(i, int) or (plist is not None and i not in known): raise ValueError("indexer %r isn't in Prowlarr" % i)
                urls.append(torznab_url(base, i, pkey))
            v = keep_ext + urls
        new[k] = v
        said.append(k)
    # cross-seed's own relationship rules, checked here for a friendlier message
    ers, eo, sc = (dur_ms(new.get(x)) if new.get(x) else None for x in ("excludeRecentSearch", "excludeOlder", "searchCadence"))
    if ers and eo and not 2 * ers <= eo <= 5 * ers: raise ValueError("excludeOlder must be 2 to 5 times excludeRecentSearch")
    if ers and sc and sc * 3 > ers: raise ValueError("searchCadence must be at most a third of excludeRecentSearch")
    sfe = new.get("seasonFromEpisodes")
    if sfe is not None and sfe < 1 and new.get("matchMode", "flexible") != "partial": raise ValueError("seasonFromEpisodes below 1 needs matchMode partial")
    return new, said


def _with_code(js, code):
    for k, expr in code.items(): js = js.replace(json.dumps("@@CODE:%s@@" % k), expr)
    return js


def write_config(new, note):
    new = dict(new)
    code = code_keys()
    for k in code:
        if k in new: new[k] = "@@CODE:%s@@" % k
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bak = "%s.bak-%s-dash" % (CFG, stamp)
    n = 1
    while os.path.exists(bak):          # two saves in the same second must not overwrite the older backup
        n += 1; bak = "%s.bak-%s-%d-dash" % (CFG, stamp, n)
    shutil.copy2(CFG, bak)
    body = ('"use strict";\n// Written by the cross-seed dashboard %s: %s\n'
            '// Previous version: %s\nmodule.exports = %s;\n') % (time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), note, os.path.basename(bak), _with_code(json.dumps(new, indent=4), code))
    st = os.stat(CFG)
    tmp = CFG + ".tmp-dash"
    with open(tmp, "w") as f: f.write(body)
    os.chmod(tmp, 0o600)
    if os.geteuid() == 0:   # running as root (sidecar): give the file back to cross-seed's user
        os.chown(tmp, st.st_uid, st.st_gid); os.chown(bak, st.st_uid, st.st_gid)
    os.replace(tmp, CFG)
    for old in sorted(glob.glob(CFG + ".bak-*-dash"), key=lambda p: (os.path.getmtime(p), p))[:-KEEP_BACKUPS]: os.remove(old)
    return bak


# ------------------------------------------------------------------ requests
def handle(req, cfg, pkey, plist):
    kind = req.get("kind")
    if kind == "settings":
        if search_running(): raise ValueError("a backfill is running; changing settings restarts cross-seed and would stop it")
        if req.get("rev") != config_rev(): raise ValueError("config.js changed since you opened the page; reload and try again")
        new, said = validate(req.get("changes"), cfg, pkey, plist)
        bak = write_config(new, "changed " + ", ".join(said))
        ok, msg = restart_and_verify()
        if ok: return "Saved %s and restarted cross-seed. It accepted the settings." % ", ".join(said), []
        shutil.copy2(bak, CFG)
        ok2, msg2 = restart_and_verify()
        raise ValueError("cross-seed rejected the new settings, so the old ones are back%s. %s" % ("" if ok2 else " (but it still didn't start cleanly: check it!)", " | ".join(msg)))
    if kind == "job":
        name = req.get("name")
        if name not in JOBS: raise ValueError("unknown job")
        body = {"name": name}
        if name == "search":
            if req.get("ignoreExcludeRecentSearch"): body["ignoreExcludeRecentSearch"] = True
            if req.get("ignoreExcludeOlder"): body["ignoreExcludeOlder"] = True
        code, text = daemon_call("/api/job", body, cfg)
        if code != 200: raise ValueError(scrub(text)[:300] or "HTTP %d" % code)
        return scrub(text)[:300], []
    if kind == "webhook":
        p = req.get("path") or ""
        dirs = [str(d).rstrip("/") + "/" for d in cfg.get("dataDirs") or []]
        if not any(p.startswith(d) for d in dirs) or ".." in p or len(p) > 500 or "\n" in p: raise ValueError("pick a film or show from your library (cross-seed's dataDirs)")
        body = {"path": p, "ignoreExcludeRecentSearch": bool(req.get("ignoreExcludeRecentSearch", True))}
        code, text = daemon_call("/api/webhook", body, cfg)
        if code not in (200, 204): raise ValueError(scrub(text)[:300] or "HTTP %d" % code)
        return "Search queued for %s. Results show under Activity once it finishes." % os.path.basename(p.rstrip("/")), []
    if kind == "backfill":
        if search_running(): raise ValueError("a backfill is already running")
        ids = req.get("indexers") or []
        cur = {x["id"] for x in torznab_ids(cfg) if "id" in x}
        if not ids or any(not isinstance(i, int) or i not in cur for i in ids): raise ValueError("pick indexers that cross-seed already uses")
        delay = req.get("delay")
        if not isinstance(delay, int) or not 30 <= delay <= 600: raise ValueError("delay must be 30 to 600 seconds")
        names = {p["id"]: p["name"] for p in plist or []}
        label = re.sub(r"[^a-z0-9]+", "-", "-".join(re.sub(r"\s*\(.*?\)", "", names.get(i, str(i))) for i in ids).lower()).strip("-")[:60] or "backfill"
        logname = "%s-backfill-%s.log" % (label, time.strftime("%Y%m%d-%H%M"))
        base, _ = prowlarr_base(cfg)
        urls = [torznab_url(base, i, pkey) for i in ids]
        args = ["cross-seed", "search", "--torznab"] + urls + ["--delay", str(delay)]
        if req.get("noExcludeOlder", True): args.append("--no-exclude-older")
        cmd = "exec " + " ".join("'%s'" % a.replace("'", "") for a in args) + " >> '%s/logs/%s' 2>&1" % (IN_CONTAINER.replace("'", ""), logname)
        r = sh(dexec("-d") + [CONTAINER, "sh", "-c", cmd])
        if r.returncode: raise ValueError("couldn't start the backfill: " + scrub(r.stderr)[:200])
        with open(BF_STATE, "w") as f: json.dump({"started": now(), "log": logname, "label": label, "indexers": ids, "user": req.get("user")}, f)
        return "Backfill started on %s, one search every %d s. Log: %s. cross-seed restarts by itself when it ends." % (
            ", ".join(names.get(i, str(i)) for i in ids), delay, logname), []
    if kind == "stop-backfill":
        if not search_running(): raise ValueError("no backfill is running")
        sh(dexec() + [CONTAINER, "pkill", "-f", "cross-seed search"])
        bf = None
        if os.path.exists(BF_STATE):
            with open(BF_STATE) as f: bf = json.load(f)
        if not bf or bf.get("finished"):   # started outside the dashboard: still restart cross-seed afterwards
            with open(BF_STATE, "w") as f: json.dump({"started": now() - 60, "label": "stopped backfill", "user": req.get("user")}, f)
        return "Backfill stopped. cross-seed restarts within a minute to put its indexers back.", []
    if kind == "restart":
        if search_running() and not req.get("force"): raise ValueError("a backfill is running and a restart would stop it")
        ok, msg = restart_and_verify()
        if not ok: raise ValueError("cross-seed didn't come back cleanly: " + " | ".join(msg))
        return "cross-seed restarted and its config checked out.", []
    if kind == "retry-remove":
        name = req.get("name") or ""
        src = os.path.join(RETRY_DIR, name)
        if "/" in name or not name.endswith(".torrent") or not os.path.isfile(src): raise ValueError("that file isn't in the retry folder any more")
        os.makedirs(REMOVED, exist_ok=True)
        shutil.move(src, os.path.join(REMOVED, time.strftime("%Y%m%d-%H%M%S-") + name))
        return "Moved %s out of the retry folder (kept in the dashboard's removed-retries folder)." % name, []
    raise ValueError("unknown request")


# ------------------------------------------------------------------ status
def publish(cfg, plist, current=None):
    present = {}
    code = code_keys()
    for k, spec in CAT.items():
        if k in code:
            present[k] = {"locked": True, "value": "set by code in config.js: %s" % code[k], "set": True}
        elif spec["kind"] == "locked":
            v = cfg.get(k)
            if k == "apiKey": shown = "set in config.js" if v else "automatic (from cross-seed's database)"
            elif isinstance(v, list): shown = [host_only(x) for x in v]
            else: shown = v
            present[k] = {"locked": True, "value": shown, "set": k in cfg}
        elif spec["kind"] == "torznab":
            present[k] = {"value": torznab_ids(cfg), "set": True}
        else:
            present[k] = {"value": cfg.get(k, spec.get("default")), "set": k in cfg}
    extra = sorted(set(cfg) - set(CAT))
    retries = []
    if os.path.isdir(RETRY_DIR):
        for n in sorted(os.listdir(RETRY_DIR)):
            p = os.path.join(RETRY_DIR, n)
            if os.path.isfile(p): retries.append({"name": n, "size": os.path.getsize(p), "mtime": os.path.getmtime(p)})
    bf = None
    if os.path.exists(BF_STATE):
        with open(BF_STATE) as f: bf = json.load(f)
    hist = []
    if os.path.exists(HISTORY):
        with open(HISTORY) as f: hist = [json.loads(l) for l in f.readlines()[-60:] if l.strip()]
    pend = sorted(os.path.basename(p) for p in glob.glob(QUEUE + "/*.json"))
    out = {"updated": now(), "rev": config_rev(), "settings": present, "unknown_keys": extra,
           "catalogue": {k: {x: y for x, y in v.items()} for k, v in CAT.items()},
           "prowlarr": plist, "daemon": daemon_state(), "search_running": search_running(), "backfill": bf,
           "retries": retries, "pending": len(pend), "current": current, "history": hist[::-1]}
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f: f.write(scrub_json(out))
    os.chmod(tmp, 0o644); os.replace(tmp, STATUS)


def scrub_json(obj):
    s = json.dumps(obj)
    for sec in SECRETS: s = s.replace(sec, "•••")
    return s


def finish_backfill_if_done():
    """A backfill leaves cross-seed's indexer flags changed, so restart it once the search process ends."""
    if not os.path.exists(BF_STATE): return
    with open(BF_STATE) as f: bf = json.load(f)
    if bf.get("finished") or search_running() or now() - bf.get("started", 0) < 20: return
    ok, msg = restart_and_verify()
    bf.update(finished=now(), restart_ok=ok)
    with open(BF_STATE, "w") as f: json.dump(bf, f)
    log_history({"id": "bf-%d" % bf["started"], "at": now(), "user": "automatic", "kind": "backfill-finished",
                 "ok": ok, "result": "Backfill %s ended; cross-seed restarted%s." % (bf.get("label"), "" if ok else " but didn't come back cleanly: " + " | ".join(msg))})


def main():
    global SECRETS
    os.makedirs(CTL, exist_ok=True)
    loop = "--loop" in sys.argv
    if loop: print("crossseed-ctl: watching %s for requests (cross-seed container %r)" % (QUEUE, CONTAINER), flush=True)
    t_end = float("inf") if loop else now() + RUN_FOR
    plist, last_pub = None, 0
    while now() < t_end:
        try:
            cfg = read_config()
            SECRETS = secrets_of(cfg)
            pkey = None
            if plist is None:
                try: pkey, plist = prowlarr(cfg)
                except Exception: pkey, plist = None, None
            else:
                pkey = prowlarr_key(cfg)
            finish_backfill_if_done()
            reqs = sorted(glob.glob(QUEUE + "/*.json"))
            for path in reqs:
                try:
                    with open(path) as f: req = json.load(f)
                except Exception:
                    os.remove(path); continue
                os.remove(path)
                rec = {"id": req.get("id"), "at": now(), "user": req.get("user") or "?", "kind": req.get("kind"),
                       "what": scrub(req.get("summary") or req.get("kind"))[:200]}
                publish(cfg, plist, current=rec)
                try:
                    msg, _ = handle(req, cfg, pkey, plist)
                    rec.update(ok=True, result=scrub(msg))
                except ValueError as e:
                    rec.update(ok=False, result=scrub(e)[:600])
                except Exception as e:
                    rec.update(ok=False, result="%s: %s" % (type(e).__name__, scrub(e)[:300]))
                rec["done"] = now()
                log_history(rec)
                try: cfg = read_config(); SECRETS = secrets_of(cfg)
                except Exception: pass
                publish(cfg, plist); last_pub = now()
            if now() - last_pub > 10:
                publish(cfg, plist); last_pub = now()
        except Exception as e:
            try:
                msg = "%s %s: %s" % (time.strftime("%F %T"), type(e).__name__, scrub(e)[:300])
                with open(STATUS + ".err", "w") as f: f.write(msg + "\n")
                if loop: print(msg, flush=True)
            except Exception: pass
        time.sleep(POLL)


def health():
    """Exit 0 if the helper published its status in the last 2 minutes (for a Docker health check)."""
    try: age = time.time() - os.path.getmtime(STATUS)
    except OSError: age = None
    print("status age: %s" % ("missing" if age is None else "%d s" % age))
    sys.exit(0 if age is not None and age < 120 else 1)


if __name__ == "__main__":
    if "--health" in sys.argv: health()
    main()
