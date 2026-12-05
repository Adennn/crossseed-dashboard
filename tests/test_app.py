"""End-to-end tests for app.py: run with  python3 -m unittest discover -s tests -v"""
import json, os, re, sys, time, unittest, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import App, FakeGitHub, FakeIdP, FakeQB, XSS, crossseed_dir, torrent


def data_ok(app):
    code, d = app.json("/api/data")
    assert code == 200, (code, d)
    return d


class ReadOnlyData(unittest.TestCase):
    """What /api/data returns, with normal and awkward inputs."""

    @classmethod
    def setUpClass(cls):
        cls.qb = FakeQB([torrent("Film.2001.1080p.BluRay.x264-GRP", "alpha.example"),
                         torrent("Film.2001.1080p.BluRay.x264-GRP", "beta.example", xs=True, save_path="/data/cross-seed/Beta (cross-seed)"),
                         torrent(XSS, "beta.example", xs=True, uploaded=0),
                         torrent("Show.S01.2160p.WEB-DL", "gamma.example", xs=True, tags="cross-seed, other", category="", save_path="/x"),
                         torrent("NoTracker", "", xs=True, tracker=""),
                         torrent("Zero.Size", "beta.example", xs=True, size=0, uploaded=0)])
        cls.cs = crossseed_dir(names=["Film.2001"], indexers=["Beta (cross-seed)", XSS], hosts=["beta.example", "gamma.example"],
                               log_lines=[("info", "[rss] Found Film.2001 [abcdef12...] on Beta (cross-seed) by MATCH"),
                                          ("warn", "Failed to reach https://tracker.beta.example/api?apikey=SECRETKEY&passkey=PK (timeout)"),
                                          ("error", "Found %s [00ff00ff...] on %s by MATCH" % (XSS, XSS)),
                                          ("info", "[rss] RSS scan complete - checked 12 new candidates")],
                               backfill="2026-01-01 00:00:00 info: [search] (3/10) Searching for X\n")
        cls.app = App({"QB_URL": cls.qb.url, "QB_USER": "admin", "QB_PASS": "secretpw", "CROSSSEED_CONFIG_DIR": cls.cs,
                       "LINK_DIRS": "/data/cross-seed", "DASH_PASSWORD": "pw-123456"})
        assert cls.app.login("pw-123456")[0] == 200

    @classmethod
    def tearDownClass(cls): cls.app.close(); cls.qb.close()

    def test_counts_and_cross_seed_rules(self):
        d = data_ok(self.app)
        self.assertEqual(d["errors"], {})
        self.assertEqual(d["totals"]["xs"]["n"], 5)      # tag, tag-in-list, category, no tracker, zero size
        self.assertEqual(d["totals"]["other"]["n"], 1)

    def test_indexer_from_link_dir(self):
        d = data_ok(self.app)
        names = {t["indexer"] for t in d["torrents"]}
        self.assertIn("Beta (cross-seed)", names)
        self.assertIn("", names)                          # not under LINK_DIRS

    def test_no_secrets_leave_the_server(self):
        code, h, raw = self.app.req("/api/data")
        txt = raw.decode()
        for s in ("PASSKEY123", "SECRETKEY", "SECRETPASSKEY", "passkey=", "apikey=", "secretpw"):
            self.assertNotIn(s, txt)

    def test_warnings_are_cleaned(self):
        d = data_ok(self.app)
        w = " ".join(x["msg"] for x in d["activity"]["warnings"])
        self.assertIn("<tracker.beta.example>", w)
        self.assertNotIn("SECRETKEY", w)

    def test_backfill_parsed(self):
        bf = data_ok(self.app)["activity"]["backfill"]
        self.assertEqual((bf["done"], bf["total"]), (3, 10))

    def test_zero_size_and_missing_tracker_dont_break(self):
        d = data_ok(self.app)
        self.assertTrue(any(t["name"] == "Zero.Size" for t in d["torrents"]))
        self.assertTrue(any(t["host"] == "" and t["tracker"] == "unknown" for t in d["torrents"]))

    def test_setup_check_quiet_when_fine(self):
        self.assertEqual([x for x in data_ok(self.app)["setup"] if x["level"] in ("bad", "warn")], [])

    def test_static_files_and_404s(self):
        for p in ("/", "/index.html", "/login", "/favicon.svg", "/favicon.png", "/favicon.ico", "/apple-touch-icon.png"):
            self.assertEqual(self.app.req(p)[0], 200, p)
        for p in ("/../app.py", "/app.py", "/%2e%2e/app.py", "/static/../app.py", "/api/nope", "/.secret"):
            self.assertEqual(self.app.req(p)[0], 404, p)

    def test_security_headers(self):
        code, h, _ = self.app.req("/")
        self.assertEqual(h.get("X-Frame-Options"), "DENY")
        self.assertEqual(h.get("X-Content-Type-Options"), "nosniff")


class InjectRetryWarnings(unittest.TestCase):
    """cross-seed's hourly "Will not delete <file>.torrent: <reason>" retries are grouped by file and reason."""

    LONG = ("Some.Very.Long.Film.Title.With.Many.Words.In.It.2001.Remastered.Extended.Directors.Cut"
            ".1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-GRP")
    PATH = "/config/cross-seeds/[movie][Alpha (cross-seed)]" + LONG + "[0123abcd...].torrent"

    @classmethod
    def setUpClass(cls):
        lines = [(10 * 3600, "warn", "[inject] Will not delete %s: torrent is incomplete" % cls.PATH)]
        lines += [(h * 3600, "warn", "[inject] Will not delete %s: missing metadata from filename" % cls.PATH) for h in range(9, 0, -1)]
        cls.qb = FakeQB([torrent("Film.2001", "alpha.example", xs=True)])
        cls.cs = crossseed_dir(log_lines=lines)
        cls.app = App({"QB_URL": cls.qb.url, "QB_USER": "admin", "QB_PASS": "secretpw", "CROSSSEED_CONFIG_DIR": cls.cs,
                       "DASH_PASSWORD": "pw-123456"})
        assert cls.app.login("pw-123456")[0] == 200

    @classmethod
    def tearDownClass(cls): cls.app.close(); cls.qb.close()

    def test_long_file_name_keeps_reasons_apart(self):
        w = [x for x in data_ok(self.app)["activity"]["warnings"] if x.get("file") == self.LONG]
        by_kind = {x["kind"]: x for x in w}
        self.assertEqual(len(w), 2, w)
        self.assertEqual(set(by_kind), {"incomplete", "leftover"})
        self.assertEqual(by_kind["incomplete"]["n"], 1)
        self.assertEqual(by_kind["leftover"]["n"], 9)
        self.assertGreater(by_kind["leftover"]["last"], by_kind["incomplete"]["last"])
        self.assertTrue(by_kind["leftover"]["msg"].endswith("missing metadata from filename"))
        self.assertTrue(by_kind["incomplete"]["msg"].endswith("torrent is incomplete"))


class EmptyAndBroken(unittest.TestCase):
    def test_empty_qbittorrent_and_empty_db(self):
        qb = FakeQB([]); cs = crossseed_dir(names=[], indexers=[], hosts=["x.example"])
        app = App({"QB_URL": qb.url, "QB_USER": "admin", "QB_PASS": "secretpw", "CROSSSEED_CONFIG_DIR": cs})
        try:
            d = data_ok(app)
            self.assertEqual(d["totals"]["xs"]["n"], 0)
            self.assertEqual(d["torrents"], [])
        finally: app.close(); qb.close()

    def test_setup_check_messages(self):
        qb = FakeQB([torrent("A", "a.example")])
        cases = [({"QB_URL": "http://127.0.0.1:9", "CROSSSEED_CONFIG_DIR": "/nonexistent"}, ["Can't reach qBittorrent", "Nothing is mounted", "No sign-in"]),
                 ({"QB_URL": qb.url, "QB_USER": "admin", "QB_PASS": "wrong", "CROSSSEED_CONFIG_DIR": "/tmp"}, ["rejected the login", "cross-seed.db isn't"]),
                 ({"QB_URL": qb.url, "QB_USER": "admin", "QB_PASS": "secretpw", "CROSSSEED_CONFIG_DIR": crossseed_dir()}, ["No cross-seeds found"])]
        try:
            for env, want in cases:
                app = App(env)
                try:
                    titles = " | ".join(x["title"] for x in data_ok(app)["setup"])
                    for w in want: self.assertIn(w, titles, env)
                finally: app.close()
        finally: qb.close()

    def test_example_password_flagged(self):
        app = App({"QB_URL": "http://127.0.0.1:9", "DASH_PASSWORD": "pick-a-password", "CROSSSEED_CONFIG_DIR": "/nonexistent"})
        try:
            self.assertEqual(app.login("pick-a-password")[0], 200)   # still works, but the page says to change it
            bad = [x["title"] for x in data_ok(app)["setup"] if x["level"] == "bad"]
            self.assertTrue(any("example one" in t for t in bad), bad)
        finally: app.close()

    def test_unwritable_state_folder_still_signs_in_and_explains(self):
        # e.g. an Unraid appdata folder created as root while the dashboard runs as 99:100
        app = App({"QB_URL": "http://127.0.0.1:9", "DASH_PASSWORD": "pw-123456", "CROSSSEED_CONFIG_DIR": "/nonexistent",
                   "STATE_DIR": "/dev/null/state"})
        try:
            self.assertEqual(app.login("pw-123456")[0], 200)
            bad = [x for x in data_ok(app)["setup"] if x["level"] == "bad" and x["title"].startswith("Can't save to")]
            self.assertTrue(bad and "chown" in bad[0]["fix"], bad)
        finally: app.close()

    def test_corrupt_db_reports_not_crashes(self):
        cs = crossseed_dir()
        with open(os.path.join(cs, "cross-seed.db"), "wb") as f: f.write(b"this is not sqlite" * 100)
        qb = FakeQB([torrent("A", "a.example", xs=True)])
        app = App({"QB_URL": qb.url, "QB_USER": "admin", "QB_PASS": "secretpw", "CROSSSEED_CONFIG_DIR": cs})
        try:
            d = data_ok(app)
            self.assertIn("crossseed", d["errors"])
            self.assertTrue(any("cross-seed.db" in x["title"] for x in d["setup"]))
        finally: app.close(); qb.close()


class PasswordSignIn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = App({"QB_URL": "http://127.0.0.1:9", "DASH_PASSWORD": "pw-123456", "CROSSSEED_CONFIG_DIR": "/nonexistent"})

    @classmethod
    def tearDownClass(cls): cls.app.close()

    def setUp(self): self.app.jar.clear()

    def test_pages_need_sign_in(self):
        self.assertEqual(self.app.req("/")[0], 303)
        self.assertEqual(self.app.req("/api/data")[0], 401)
        self.assertEqual(self.app.req("/api/trackers")[0], 401)
        self.assertEqual(self.app.req("/login")[0], 200)
        self.assertEqual(self.app.req("/healthz")[0], 200)

    def test_wrong_then_right(self):
        self.assertEqual(self.app.login("nope")[0], 401)
        self.assertEqual(self.app.login("pw-123456")[0], 200)
        self.assertEqual(self.app.req("/api/data")[0], 200)
        self.assertEqual(self.app.req("/logout")[0], 303)

    def test_login_needs_same_origin(self):
        code, _ = self.app.json("/login", data={"password": "pw-123456"}, headers={"Origin": "http://evil.example"})
        self.assertEqual(code, 403)

    def test_forged_and_expired_cookies(self):
        self.app.login("pw-123456")
        c = next(c for c in self.app.jar if c.name == "xsdash")
        exp, u, m, sig = c.value.split(".")
        for bad in ("%s.%s.%s.%s" % (str(int(exp) + 999), u, m, sig), "%s.%s.%s.%s" % (exp, "YWRtaW4y", m, sig),
                    "%s.%s.oidc.%s" % (exp, u, sig), "1.%s.%s.%s" % (u, m, sig), "garbage", ""):
            self.app.jar.clear()
            self.assertEqual(self.app.req("/api/data", headers={"Cookie": "xsdash=" + bad})[0], 401, bad)

    def test_lockout_after_five_wrong(self):
        app = App({"QB_URL": "http://127.0.0.1:9", "DASH_PASSWORD": "pw-123456"})
        try:
            codes = [app.login("wrong")[0] for _ in range(6)]
            self.assertEqual(codes[-1], 429)
            self.assertEqual(app.login("pw-123456")[0], 429)   # locked even with the right password
        finally: app.close()

    def test_lockout_per_visitor_behind_trusted_proxy(self):
        # Behind a reverse proxy every request comes from the proxy's address. With TRUSTED_PROXIES the
        # lockout counts the visitor's address from X-Forwarded-For, so one visitor can't lock out the rest.
        app = App({"QB_URL": "http://127.0.0.1:9", "DASH_PASSWORD": "pw-123456", "TRUSTED_PROXIES": "127.0.0.1"})
        try:
            xff = lambda ip: {"Origin": app.base, "X-Forwarded-For": ip}
            codes = [app.json("/login", data={"password": "wrong"}, headers=xff("203.0.113.5"))[0] for _ in range(6)]
            self.assertEqual(codes[-1], 429)
            self.assertEqual(app.json("/login", data={"password": "pw-123456"}, headers=xff("203.0.113.5"))[0], 429)
            self.assertEqual(app.json("/login", data={"password": "pw-123456"}, headers=xff("203.0.113.6"))[0], 200)
            # a made-up address on the left doesn't get the locked-out visitor a fresh count
            self.assertEqual(app.json("/login", data={"password": "pw-123456"}, headers=xff("198.51.100.1, 203.0.113.5"))[0], 429)
        finally: app.close()

    def test_forwarded_for_ignored_without_trusted_proxies(self):
        app = App({"QB_URL": "http://127.0.0.1:9", "DASH_PASSWORD": "pw-123456"})
        try:
            for i in range(5): app.json("/login", data={"password": "wrong"}, headers={"Origin": app.base, "X-Forwarded-For": "203.0.113.%d" % i})
            self.assertEqual(app.json("/login", data={"password": "pw-123456"}, headers={"Origin": app.base, "X-Forwarded-For": "203.0.113.99"})[0], 429)
        finally: app.close()

    def test_bad_bodies(self):
        for body in (b"not json", b"[]", b'{"password": null}', b"{" * 5000):
            code, _, _ = self.app.req("/login", data=body, headers={"Origin": self.app.base, "Content-Type": "application/json"})
            self.assertIn(code, (400, 401), body[:20])


class ProxyHeaderSignIn(unittest.TestCase):
    def test_header_only_from_trusted_proxy(self):
        app = App({"QB_URL": "http://127.0.0.1:9", "AUTH_HEADER": "Remote-User", "TRUSTED_PROXIES": "127.0.0.1"})
        app2 = App({"QB_URL": "http://127.0.0.1:9", "AUTH_HEADER": "Remote-User", "TRUSTED_PROXIES": "10.9.9.9"})
        try:
            self.assertEqual(app.req("/api/data")[0], 401)
            self.assertEqual(app.req("/api/data", headers={"Remote-User": "bob"})[0], 200)
            self.assertEqual(app2.req("/api/data", headers={"Remote-User": "bob"})[0], 401)
        finally: app.close(); app2.close()


class OIDC(unittest.TestCase):
    def run_flow(self, app):
        """Follow the sign-in redirects by hand; returns the final redirect target."""
        code, h, _ = app.req("/oidc/login")
        self.assertEqual(code, 303)
        import urllib.request
        loc = h["Location"]
        r = urllib.request.build_opener(__import__("harness").NoRedirect())
        try: r.open(loc)
        except urllib.error.HTTPError as e: back = e.headers["Location"]
        u = urllib.parse.urlparse(back)
        code, h, _ = app.req(u.path + "?" + u.query)
        self.assertEqual(code, 303)
        return h["Location"]

    def make(self, idp, **extra):
        env = {"QB_URL": "http://127.0.0.1:9", "OIDC_ISSUER": idp.iss, "OIDC_CLIENT_ID": "dash", "OIDC_CLIENT_SECRET": "s3cret",
               "OIDC_ALLOW_HTTP": "1", "PUBLIC_ORIGIN": ""}
        env.update(extra)
        return App(env)

    def test_sign_in_works(self):
        idp = FakeIdP(); app = self.make(idp)
        try:
            self.assertEqual(self.run_flow(app), "../")
            self.assertEqual(app.req("/api/data")[0], 200)
            _, info = app.json("/api/auth-info")
            self.assertEqual(info, {"password": False, "oidc": True, "oidc_name": "your identity provider"})
        finally: app.close(); idp.close()

    def test_allowed_users_and_groups(self):
        idp = FakeIdP(user="mallory", groups=["guests"])
        for extra, ok in (({"OIDC_ALLOWED_USERS": "alice"}, False), ({"OIDC_ALLOWED_GROUPS": "Guests"}, True),
                          ({"OIDC_ALLOWED_USERS": "MALLORY"}, True)):
            app = self.make(idp, **extra)
            try:
                loc = self.run_flow(app)
                self.assertEqual(loc == "../", ok, (extra, loc))
            finally: app.close()
        idp.close()

    def test_tampered_tokens_refused(self):
        for tamper in ({"claims": {"aud": "someone-else"}}, {"claims": {"nonce": "x"}}, {"claims": {"exp": 1}},
                       {"claims": {"iss": "http://evil.example"}}, {"userinfo_sub": "u2"}):
            idp = FakeIdP(tamper=tamper); app = self.make(idp)
            try:
                loc = self.run_flow(app)
                self.assertTrue(loc.startswith("../login?error="), (tamper, loc))
                self.assertEqual(app.req("/api/data")[0], 401)
            finally: app.close(); idp.close()

    def test_wrong_issuer_in_discovery(self):
        idp = FakeIdP(tamper={"disco_issuer": "http://other.example"}); app = self.make(idp)
        try:
            code, h, _ = app.req("/oidc/login")
            self.assertTrue(h["Location"].startswith("../login?error="))
        finally: app.close(); idp.close()

    def test_callback_without_matching_state(self):
        idp = FakeIdP(); app = self.make(idp)
        try:
            code, h, _ = app.req("/oidc/callback?code=x&state=y")
            self.assertTrue(h["Location"].startswith("../login?error="))
            code, h, _ = app.req("/oidc/callback?error=access_denied&error_description=" + urllib.parse.quote(XSS))
            self.assertIn("login?error=", h["Location"])
        finally: app.close(); idp.close()

    def test_https_required(self):
        idp = FakeIdP(); app = self.make(idp, OIDC_ALLOW_HTTP="")
        try:
            code, h, _ = app.req("/oidc/login")
            self.assertTrue(h["Location"].startswith("../login?error="))
        finally: app.close(); idp.close()


class TrackerEditor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = App({"QB_URL": "http://127.0.0.1:9", "DASH_PASSWORD": "pw-123456"})
        cls.app.login("pw-123456")

    @classmethod
    def tearDownClass(cls): cls.app.close()

    def test_save_and_reload(self):
        body = {"trackers": {"Example.ORG": {"name": "Ex", "seed_days": 5, "ratio": 1, "formula": "avistaz", "aliases": "a.example, b.example",
                                             "bonus_points": True, "notes": XSS, "ratio_floor": 0.4}}}
        code, r = self.app.post("/api/trackers", body)
        self.assertEqual(code, 200, r)
        _, t = self.app.json("/api/trackers")
        e = t["trackers"]["example.org"]
        self.assertEqual((e["formula"], e["aliases"], e["notes"]), ("size", ["a.example", "b.example"], XSS))
        self.assertTrue(os.path.exists(os.path.join(self.app.state, "trackers.json")))

    def test_rejects_bad_input(self):
        bad = [{"trackers": {"not a domain": {}}}, {"trackers": {"a.example": {"seed_days": -1}}}, {"trackers": {"a.example": {"ratio": "1"}}},
               {"trackers": {"a.example": {"seed_days": True}}}, {"trackers": {"a.example": {"name": "x" * 41}}},
               {"trackers": {"a.example": {"formula": "evil"}}}, {"trackers": {"a.example": {"aliases": ["<b>"]}}}, {"trackers": []}, [],
               {"trackers": {"a.example": "x"}}, {"trackers": {"a.example": {"notes": "x" * 301}}},
               {"trackers": {("t%d.example" % i): {} for i in range(201)}}]
        for b in bad:
            code, r = self.app.post("/api/trackers", b)
            self.assertEqual(code, 400, (b, r) if len(str(b)) < 200 else code)

    def test_needs_csrf_header_and_origin(self):
        body = {"trackers": {}}
        self.assertEqual(self.app.json("/api/trackers", data=body, headers={"Origin": self.app.base})[0], 403)
        self.assertEqual(self.app.post("/api/trackers", body, Origin="http://evil.example")[0], 403)

    def test_read_only_without_sign_in(self):
        app = App({"QB_URL": "http://127.0.0.1:9"})
        try:
            self.assertFalse(app.json("/api/trackers")[1]["editable"])
            self.assertEqual(app.post("/api/trackers", {"trackers": {}})[0], 403)
        finally: app.close()


class ControlQueue(unittest.TestCase):
    def test_off_by_default_and_without_sign_in(self):
        for env in ({}, {"CONTROL": "on"}):
            app = App(dict({"QB_URL": "http://127.0.0.1:9"}, **env))
            try:
                self.assertFalse(app.json("/api/ctl")[1].get("control", True))
                self.assertEqual(app.post("/api/ctl", {"kind": "job", "name": "rss"})[0], 403)
            finally: app.close()

    def test_queues_valid_requests_only(self):
        app = App({"QB_URL": "http://127.0.0.1:9", "DASH_PASSWORD": "pw-123456", "CONTROL": "on"})
        try:
            app.login("pw-123456")
            code, r = app.post("/api/ctl", {"kind": "job", "name": "rss"})
            self.assertEqual(code, 202)
            q = os.listdir(os.path.join(app.state, "queue"))
            self.assertEqual(len(q), 1)
            with open(os.path.join(app.state, "queue", q[0])) as f: self.assertEqual(json.load(f)["user"], "admin")
            self.assertEqual(app.post("/api/ctl", {"kind": "job", "name": "rss"})[0], 400)  # rate limited (2 s)
            time.sleep(2.1)
            self.assertEqual(app.post("/api/ctl", {"kind": "rm -rf"})[0], 400)
            self.assertEqual(app.post("/api/ctl", {"kind": "job"}, **{"X-Requested-With": "x"})[0], 403)
            for body in (b"[]", b"null", b"not json", b'"x"'):
                code, _, _ = app.req("/api/ctl", data=body, headers={"Origin": app.base, "X-Requested-With": "crossseed-dash", "Content-Type": "application/json"})
                self.assertEqual(code, 400, body)
        finally: app.close()


class Demo(unittest.TestCase):
    def test_demo_runs_and_stays_signed_in(self):
        app = App({"DEMO": "1", "DASH_PASSWORD": "pw-123456"})
        try:
            app.login("pw-123456")
            d = data_ok(app)
            self.assertGreater(d["totals"]["xs"]["n"], 10)
            self.assertEqual([x["title"] for x in d["setup"] if x["level"] in ("bad", "warn")], [])
            self.assertTrue(app.json("/api/trackers")[1]["editable"])
            self.assertEqual(app.post("/api/ctl", {"kind": "job", "name": "rss"})[0], 202)
        finally: app.close()


class UpdateNotice(unittest.TestCase):
    """The page gets the running version, and a newer release when the check finds one."""
    def start(self, gh, **env):
        app = App(dict({"DASH_PASSWORD": "pw-123456", "QB_URL": "http://127.0.0.1:9", "UPDATE_CHECK_URL": gh.url}, **env))
        self.addCleanup(app.close)
        app.login("pw-123456")
        return app

    def test_newer_release_shown(self):
        gh = FakeGitHub({"tag_name": "v99.0.0"}); self.addCleanup(gh.close)
        app = self.start(gh, UPDATE_CHECK="on")
        for _ in range(50):
            if gh.hits: break
            time.sleep(0.1)
        time.sleep(0.3)
        d = data_ok(app)
        self.assertEqual(gh.hits, 1)
        self.assertRegex(d["version"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(d["update"], {"version": "99.0.0", "url": "https://github.com/Adennn/crossseed-dashboard/releases/tag/v99.0.0"})

    def test_off_and_demo_never_call_out(self):
        gh = FakeGitHub({"tag_name": "v99.0.0"}); self.addCleanup(gh.close)
        for env in ({"UPDATE_CHECK": "off"}, {"UPDATE_CHECK": "on", "DEMO": "1"}):
            app = self.start(gh, **env)
            d = data_ok(app)
            self.assertIsNone(d["update"])
            self.assertTrue(d["version"])
        time.sleep(0.5)
        self.assertEqual(gh.hits, 0)


if __name__ == "__main__":
    unittest.main()
