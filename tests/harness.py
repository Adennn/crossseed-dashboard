"""Test helpers: a fake qBittorrent, a fake OIDC provider, a throwaway cross-seed folder, and a way to run app.py.

Everything is local (127.0.0.1) and made up. Python stdlib only.
"""
import base64, http.cookiejar, http.server, json, os, socket, sqlite3, subprocess, sys, tempfile, threading, time, urllib.error, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
XSS = '<img src=x onerror="window.__xss=1">"\'><svg onload=window.__xss=2>'


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def serve(handler_cls):
    port = free_port()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


# ------------------------------------------------------------------ fake qBittorrent
class FakeQB:
    def __init__(self, torrents, user="admin", password="secretpw"):
        self.torrents, self.user, self.password, self.logins = torrents, user, password, 0
        qb = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def reply(self, code, body, ctype="application/json", headers=()):
                b = body if isinstance(body, bytes) else body.encode()
                self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
                for k, v in headers: self.send_header(k, v)
                self.end_headers(); self.wfile.write(b)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0); body = dict(urllib.parse.parse_qsl(self.rfile.read(n).decode()))
                if self.path == "/api/v2/auth/login":
                    qb.logins += 1
                    if body.get("username") == qb.user and body.get("password") == qb.password:
                        return self.reply(200, "Ok.", "text/plain", [("Set-Cookie", "SID=good; path=/")])
                    return self.reply(200, "Fails.", "text/plain")
                self.reply(404, "")

            def do_GET(self):
                if "SID=good" not in (self.headers.get("Cookie") or ""): return self.reply(403, "Forbidden", "text/plain")
                if self.path.startswith("/api/v2/torrents/info"): return self.reply(200, json.dumps(qb.torrents))
                if self.path.startswith("/api/v2/transfer/info"): return self.reply(200, json.dumps({"connection_status": "connected", "up_info_speed": 1234, "dl_info_speed": 0}))
                self.reply(404, "")

        self.srv, self.port = serve(H)
        self.url = "http://127.0.0.1:%d" % self.port

    def close(self): self.srv.shutdown()


def torrent(name, host, xs=False, size=4_000_000_000, uploaded=1_000_000_000, added_days=10, **kw):
    now = time.time()
    t = {"hash": base64.b16encode(os.urandom(20)).decode().lower(), "name": name, "tracker": "https://tracker.%s/announce/PASSKEY123" % host,
         "size": size, "added_on": int(now - added_days * 86400), "uploaded": uploaded, "downloaded": 0 if xs else size,
         "upspeed": 0, "ratio": uploaded / size if size else 0, "state": "stalledUP", "progress": 1, "num_complete": 5, "num_incomplete": 0,
         "last_activity": int(now - 3600), "seeding_time": int(added_days * 86400), "tags": "cross-seed" if xs else "",
         "category": "cross-seed-link" if xs else "movies", "save_path": "/data/cross-seed/Idx" if xs else "/data/downloads"}
    t.update(kw)
    return t


# ------------------------------------------------------------------ throwaway cross-seed folder
def crossseed_dir(names=("Film.2001.1080p",), indexers=("Alpha (cross-seed)",), hosts=("alpha.example",), log_lines=(), backfill=None):
    d = tempfile.mkdtemp(prefix="xs-cs-")
    os.makedirs(os.path.join(d, "logs"))
    c = sqlite3.connect(os.path.join(d, "cross-seed.db"))
    c.executescript("""CREATE TABLE searchee(id INTEGER PRIMARY KEY, name TEXT);
      CREATE TABLE decision(id INTEGER PRIMARY KEY, searchee_id INTEGER, guid TEXT, info_hash TEXT, decision TEXT, first_seen INTEGER, last_seen INTEGER);
      CREATE TABLE indexer(id INTEGER PRIMARY KEY, name TEXT, url TEXT, active INTEGER, status TEXT, trackers TEXT);
      CREATE TABLE timestamp(searchee_id INTEGER, indexer_id INTEGER, first_searched INTEGER, last_searched INTEGER);
      CREATE TABLE job_log(name TEXT, last_run INTEGER);
      CREATE TABLE data(path TEXT, title TEXT);
      CREATE TABLE settings(id INTEGER, apikey TEXT);""")
    now = time.time() * 1000
    for i, n in enumerate(names, 1):
        c.execute("INSERT INTO searchee VALUES(?,?)", (i, n))
        c.execute("INSERT INTO data VALUES(?,?)", ("/data/movies/" + n, n))
        c.execute("INSERT INTO decision(searchee_id, guid, info_hash, decision, first_seen, last_seen) VALUES(?,?,?,?,?,?)",
                  (i, "https://tracker.%s/dl/1?passkey=SECRETPASSKEY" % hosts[0], None, "MATCH", now, now))
    for i, (n, h) in enumerate(zip(indexers, hosts), 1):
        c.execute("INSERT INTO indexer VALUES(?,?,?,?,?,?)", (i, n, "http://prowlarr:9696/%d/api?apikey=SECRETKEY" % i, 1, "", json.dumps(["tracker." + h])))
        c.execute("INSERT INTO timestamp VALUES(?,?,?,?)", (1, i, now, now))
    c.execute("INSERT INTO job_log VALUES(?,?)", ("rss", now - 600_000))
    c.commit(); c.close()
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with open(os.path.join(d, "logs", "info.%s.log" % day), "w") as f:
        for line in log_lines:                 # (level, message) or (seconds ago, level, message)
            ago, lvl, msg = line if len(line) == 3 else (0, *line)
            f.write("%s %s: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - ago)), lvl, msg))
    if backfill:
        with open(os.path.join(d, "logs", "test-backfill-1.log"), "w") as f: f.write(backfill)
    return d


# ------------------------------------------------------------------ fake GitHub releases API
class FakeGitHub:
    def __init__(self, body):
        self.body, self.hits = body, 0
        gh = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_GET(self):
                gh.hits += 1
                b = gh.body if isinstance(gh.body, bytes) else json.dumps(gh.body).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
                self.end_headers(); self.wfile.write(b)

        self.srv, port = serve(H)
        self.url = "http://127.0.0.1:%d/repos/x/y/releases/latest" % port

    def close(self): self.srv.shutdown()


# ------------------------------------------------------------------ fake OIDC provider
class FakeIdP:
    def __init__(self, user="alice", groups=("admins",), client_id="dash", secret="s3cret", tamper=None):
        self.user, self.groups, self.client_id, self.secret, self.tamper = user, list(groups), client_id, secret, tamper or {}
        self.codes = {}
        idp = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def js(self, o, code=200):
                b = json.dumps(o).encode(); self.send_response(code); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

            def do_GET(self):
                u = urllib.parse.urlparse(self.path); q = dict(urllib.parse.parse_qsl(u.query))
                if u.path == "/.well-known/openid-configuration":
                    return self.js({"issuer": idp.tamper.get("disco_issuer", idp.iss), "authorization_endpoint": idp.iss + "/authorize",
                                    "token_endpoint": idp.iss + "/token", "userinfo_endpoint": idp.iss + "/userinfo",
                                    "token_endpoint_auth_methods_supported": ["client_secret_basic"]})
                if u.path == "/authorize":
                    code = base64.b16encode(os.urandom(8)).decode()
                    idp.codes[code] = (q["nonce"], q.get("code_challenge"))
                    self.send_response(302)
                    self.send_header("Location", q["redirect_uri"] + "?" + urllib.parse.urlencode({"code": code, "state": q["state"]}))
                    self.send_header("Content-Length", "0"); return self.end_headers()
                if u.path == "/userinfo":
                    return self.js({"sub": idp.tamper.get("userinfo_sub", "u1"), "preferred_username": idp.user, "groups": idp.groups})

            def do_POST(self):
                import hashlib
                n = int(self.headers.get("Content-Length") or 0); body = dict(urllib.parse.parse_qsl(self.rfile.read(n).decode()))
                auth = base64.b64decode((self.headers.get("Authorization") or "Basic ")[6:]).decode()
                code = body.get("code")
                if auth != "%s:%s" % (idp.client_id, idp.secret) or code not in idp.codes: return self.js({"error": "invalid_client"}, 401)
                nonce, challenge = idp.codes.pop(code)
                verifier = body.get("code_verifier", "")
                if base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode() != challenge:
                    return self.js({"error": "invalid_grant"}, 400)
                claims = {"iss": idp.iss, "aud": idp.client_id, "sub": "u1", "nonce": nonce, "exp": time.time() + 300}
                claims.update(idp.tamper.get("claims", {}))
                enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
                self.js({"id_token": "e30." + enc(claims) + ".sig", "access_token": "at", "token_type": "Bearer"})

        self.srv, self.port = serve(H)
        self.iss = "http://127.0.0.1:%d" % self.port

    def close(self): self.srv.shutdown()


# ------------------------------------------------------------------ the app under test
class App:
    def __init__(self, env):
        self.port = free_port()
        self.state = tempfile.mkdtemp(prefix="xs-state-")
        e = dict(os.environ, STATIC_DIR=ROOT, STATE_DIR=self.state, PORT=str(self.port), TRACKERS_FILE="/nonexistent/trackers.json")
        for k in ("DASH_PASSWORD", "OIDC_ISSUER", "AUTH_HEADER", "TRUSTED_PROXIES", "CONTROL", "DEMO", "TZ", "UPDATE_CHECK_URL"): e.pop(k, None)
        e["UPDATE_CHECK"] = "off"    # tests never call GitHub; a test turns it on with a fake UPDATE_CHECK_URL
        e.update({k: str(v) for k, v in env.items()})
        self.proc = subprocess.Popen([sys.executable, "-u", os.path.join(ROOT, "app.py")], env=e, cwd=ROOT,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.base = "http://127.0.0.1:%d" % self.port
        for _ in range(100):
            try:
                urllib.request.urlopen(self.base + "/healthz", timeout=1); break
            except Exception: time.sleep(0.1)
        else:
            raise RuntimeError("app didn't start: " + self.output())
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), NoRedirect())

    def output(self):
        try: self.proc.terminate(); return self.proc.communicate(timeout=5)[0]
        except Exception: return ""

    def close(self):
        if self.proc.poll() is None: self.proc.terminate(); self.proc.wait(5)

    def req(self, path, data=None, headers=None, method=None, follow=False):
        h = dict(headers or {})
        if data is not None and not isinstance(data, bytes): data = json.dumps(data).encode(); h.setdefault("Content-Type", "application/json")
        r = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar)) if follow else self.opener
        try:
            with op.open(r, timeout=30) as resp: return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e: return e.code, dict(e.headers), e.read()

    def json(self, path, **kw):
        code, h, b = self.req(path, **kw)
        return code, (json.loads(b) if b and b[:1] in (b"{", b"[") else b)

    def post(self, path, body, **extra):
        h = {"Origin": self.base, "X-Requested-With": "crossseed-dash"}; h.update(extra)
        return self.json(path, data=body, headers=h)

    def login(self, password):
        return self.json("/login", data={"password": password}, headers={"Origin": self.base})


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None
