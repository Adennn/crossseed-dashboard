"""Unit tests for pieces of app.py that don't need a server."""
import importlib.util, os, sqlite3, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_app(**env):
    os.environ.update({"STATE_DIR": tempfile.mkdtemp(), "QB_URL": "http://127.0.0.1:9", **env})
    spec = importlib.util.spec_from_file_location("app_under_test", os.path.join(ROOT, "app.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


def fake_request(peer, *xff):
    import http.client, types
    h = http.client.HTTPMessage()
    for v in xff: h["X-Forwarded-For"] = v
    return types.SimpleNamespace(client_address=(peer, 50000), headers=h)


class ClientAddress(unittest.TestCase):
    """Which address the login lockout counts, with and without TRUSTED_PROXIES."""
    def tearDown(self): os.environ.pop("TRUSTED_PROXIES", None)

    def test_ignores_forwarded_for_without_trusted_proxies(self):
        a = load_app(TRUSTED_PROXIES="")
        self.assertEqual(a.client_ip(fake_request("172.18.0.5", "203.0.113.7")), "172.18.0.5")

    def test_reads_forwarded_for_from_trusted_proxy(self):
        a = load_app(TRUSTED_PROXIES="172.18.0.0/16, 10.0.0.2")
        ip = lambda *r: a.client_ip(fake_request(*r))
        self.assertEqual(ip("172.18.0.5", "203.0.113.7"), "203.0.113.7")
        self.assertEqual(ip("172.18.0.5"), "172.18.0.5")                          # no header: the proxy itself
        self.assertEqual(ip("192.0.2.9", "203.0.113.7"), "192.0.2.9")             # not from a trusted proxy: header ignored
        # a visitor can put anything at the left; the proxy's own entry on the right wins
        self.assertEqual(ip("172.18.0.5", "198.51.100.1, 203.0.113.7"), "203.0.113.7")
        # two trusted proxies in a row (10.0.0.2 in front of 172.18.0.5)
        self.assertEqual(ip("172.18.0.5", "203.0.113.7, 10.0.0.2"), "203.0.113.7")
        # the header sent twice counts as one list
        self.assertEqual(ip("172.18.0.5", "198.51.100.1", "203.0.113.7"), "203.0.113.7")
        # ports, brackets and IPv4-mapped IPv6
        self.assertEqual(ip("172.18.0.5", "203.0.113.7:4431"), "203.0.113.7")
        self.assertEqual(ip("172.18.0.5", "[2001:db8::1]:4431"), "2001:db8::1")
        self.assertEqual(ip("::ffff:172.18.0.5", "203.0.113.7"), "203.0.113.7")
        # garbage stops the walk at the last address that made sense
        self.assertEqual(ip("172.18.0.5", "203.0.113.7, unknown"), "172.18.0.5")
        self.assertEqual(ip("172.18.0.5", "unknown, 203.0.113.7"), "203.0.113.7")
        # every hop trusted: the furthest one
        self.assertEqual(ip("172.18.0.5", "10.0.0.2"), "10.0.0.2")


class Units(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.a = load_app()

    def test_tracker_domains(self):
        t = self.a.tracker_of
        self.assertEqual(t("https://tracker.example.org:443/a/PASSKEY/announce"), "example.org")
        self.assertEqual(t("https://announce.tracker.example.co.uk/x"), "example.co.uk")
        self.assertEqual(t("udp://10.0.0.5:6969/announce"), "10.0.0.5")
        self.assertEqual(t("example.org"), "")
        self.assertEqual(t(""), "")
        self.assertEqual(t(None), "")

    def test_release_parsing(self):
        r = self.a.release
        self.assertEqual(r("Film.2001.2160p.UHD.BluRay.REMUX.HDR"), ("Remux", "2160p"))
        self.assertEqual(r("Show.S01.1080p.WEB-DL.DDP5.1"), ("WEB-DL", "1080p"))
        self.assertEqual(r(None), ("Other", "SD / other"))

    def test_rule_hours(self):
        h = self.a.rule_hours
        self.assertIsNone(h(None, 1e9))
        self.assertEqual(h({"formula": "", "days": 3, "ratio": None}, 0), 72)
        self.assertAlmostEqual(h({"formula": "size", "days": None, "ratio": None}, 10e9), 116)
        self.assertAlmostEqual(h({"formula": "avistaz", "days": None, "ratio": None}, 1e9), 96)
        self.assertGreater(h({"formula": "size", "days": None, "ratio": None}, 100e9), h({"formula": "size", "days": None, "ratio": None}, 50e9))

    def test_since_and_deltas(self):
        pts = [(100, 0), (200, 50), (300, 40), (400, 90)]
        self.assertEqual(self.a.deltas(pts), [(200, 50), (400, 50)])      # a drop (re-added torrent) counts as nothing
        self.assertEqual(self.a.since(pts, 250, 90), 40)
        self.assertEqual(self.a.since(pts, 50, 90), 90)
        self.assertIsNone(self.a.since([], 50, 90))
        self.assertEqual(self.a.since(pts, 500, 10), 0)

    def test_compaction_keeps_one_per_hour_then_day(self):
        now = time.time(); c = self.a.state()
        with c:
            for i in range(0, 200 * 86400, 1800):          # 200 days of 30-minute snapshots
                c.execute("INSERT INTO snaps VALUES(?,?,?)", ("h1", now - i, 10_000_000 - i))
        c.close()
        self.a.compact()
        c = self.a.state()
        recent = c.execute("SELECT count(*) FROM snaps WHERE ts >= ?", (now - 14 * 86400,)).fetchone()[0]
        mid = c.execute("SELECT count(*) FROM snaps WHERE ts < ? AND ts >= ?", (now - 14 * 86400, now - 120 * 86400)).fetchone()[0]
        old = c.execute("SELECT count(*) FROM snaps WHERE ts < ?", (now - 120 * 86400,)).fetchone()[0]
        newest = c.execute("SELECT max(ts) FROM snaps").fetchone()[0]
        c.close()
        self.assertAlmostEqual(recent, 14 * 48, delta=2)
        self.assertAlmostEqual(mid, 106 * 24, delta=26)
        self.assertAlmostEqual(old, 80, delta=2)
        self.assertAlmostEqual(newest, now, delta=1)

    def test_log_time_zone(self):
        f = tempfile.NamedTemporaryFile("w", suffix=".log", delete=False)
        f.write("2026-01-15 10:00:00 info: hello\n\x1b[32m2026-01-15 10:00:01.123 warn: coloured\x1b[0m\nnot a log line\n"); f.close()
        utc = list(self.a.parse_log(f.name))
        self.assertEqual([x[1] for x in utc], ["info", "warn"])
        self.assertEqual(utc[0][0], 1768471200)
        try:
            import zoneinfo; zoneinfo.ZoneInfo("Australia/Sydney")
        except Exception: self.skipTest("no tz database here")
        self.a.LOG_TZ = zoneinfo.ZoneInfo("Australia/Sydney")
        try: self.assertEqual(list(self.a.parse_log(f.name))[0][0], 1768471200 - 11 * 3600)
        finally: self.a.LOG_TZ = None

    def test_clean_strips_urls(self):
        self.assertEqual(self.a.clean("x https://t.example/a?passkey=P y"), "x <t.example> y")


class UpdateCheck(unittest.TestCase):
    """The once-a-day check for a newer release: compares versions and never raises."""
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from harness import FakeGitHub
        cls.gh = FakeGitHub({})
        cls.a = load_app(UPDATE_CHECK_URL=cls.gh.url)
        cls.a.print = lambda *a, **k: None

    @classmethod
    def tearDownClass(cls): cls.gh.close(); os.environ.pop("UPDATE_CHECK_URL", None)

    def check(self, tag, running="1.5.3"):
        self.a.VERSION = running; self.a.newer = None
        self.gh.body = {"tag_name": tag, "html_url": "https://evil.example/"}
        return self.a.check_update(), self.a.newer

    def test_version_tuple(self):
        self.assertEqual(self.a.version_tuple("v1.5.3"), (1, 5, 3))
        self.assertEqual(self.a.version_tuple("1.6"), (1, 6, 0))
        self.assertGreater(self.a.version_tuple("v1.10.0"), self.a.version_tuple("1.9.9"))
        for bad in ("", None, "latest", "v1.6.0-rc1", "1.6.0<script>"): self.assertIsNone(self.a.version_tuple(bad))

    def test_newer_release(self):
        ok, n = self.check("v1.6.0")
        self.assertTrue(ok)
        self.assertEqual(n, {"version": "1.6.0", "url": "https://github.com/Adennn/crossseed-dashboard/releases/tag/v1.6.0"})

    def test_same_or_older_release(self):
        self.assertEqual(self.check("v1.5.3"), (True, None))
        self.assertEqual(self.check("v1.4.9"), (True, None))
        self.assertEqual(self.check("v1.5.3", running="1.6.0"), (True, None))

    def test_odd_answers_are_ignored(self):
        for body in ({"tag_name": '"><img src=x>'}, {"message": "Not Found"}, [1, 2], b"not json"):
            self.a.newer = None; self.gh.body = body
            self.assertFalse(self.a.check_update())
            self.assertIsNone(self.a.newer)

    def test_unreachable_fails_quietly(self):
        url = self.a.UPDATE_URL
        try:
            self.a.UPDATE_URL = "http://127.0.0.1:9/nothing"; self.a.newer = None
            self.assertFalse(self.a.check_update())
            self.assertIsNone(self.a.newer)
        finally: self.a.UPDATE_URL = url

    def test_off_and_demo(self):
        self.assertTrue(load_app().UPDATE_CHECK)
        self.assertFalse(load_app(UPDATE_CHECK="off").UPDATE_CHECK)
        try:
            os.environ["UPDATE_CHECK"] = "on"
            self.assertFalse(load_app(DEMO="1").UPDATE_CHECK)
        finally: os.environ.pop("DEMO", None); os.environ.pop("UPDATE_CHECK", None)


if __name__ == "__main__":
    unittest.main()


class InjectWarnings(unittest.TestCase):
    """Grouping and naming of cross-seed's "Will not delete <file>.torrent: <reason>" warnings."""
    A = "[inject] Will not delete /config/cross-seeds/The.Hunger.Games.Sunrise.on.the.Reaping.2026.1080p.CAM.x264-DKS.torrent: missing metadata from filename"
    B = "[inject] Will not delete /config/cross-seeds/[movie][TorrentLeech (cross-seed)]Buffet.Infinity.2025.1080p.WEB.H264-OUTPOST31[f7ee2f4b...].torrent: torrent is incomplete"
    NAMES = {A: "The.Hunger.Games.Sunrise.on.the.Reaping.2026.1080p.CAM.x264-DKS", B: "Buffet.Infinity.2025.1080p.WEB.H264-OUTPOST31"}

    @classmethod
    def setUpClass(cls): cls.app = load_app()

    def test_display_names(self):
        for msg, name in self.NAMES.items():
            self.assertEqual(self.app.warning_group("warn", msg)[1]["file"], name)

    def test_page_regex_gives_same_names(self):
        import re, shutil, subprocess, json
        html = open(os.path.join(ROOT, "index.html")).read()
        rx = re.search(r"w\.msg\.match\((/cross-seeds.*?\.torrent/)\)", html).group(1)
        if not shutil.which("node"): self.skipTest("node not installed")
        out = subprocess.run(["node", "-e", "const rx=%s; console.log(JSON.stringify(%s.map(m => m.match(rx)[1])))" % (rx, json.dumps(list(self.NAMES)))],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), list(self.NAMES.values()))

    def test_same_file_different_reason_is_two_groups(self):
        path = "/config/cross-seeds/" + "Long.Name." * 20 + "2026.1080p-GRP.torrent"
        k1 = self.app.warning_group("warn", "[inject] Will not delete %s: torrent is incomplete" % path)[0]
        k2 = self.app.warning_group("warn", "[inject] Will not delete %s: missing metadata from filename" % path)[0]
        self.assertNotEqual(k1, k2)
        self.assertEqual(k1, self.app.warning_group("warn", "[inject] Will not delete %s: torrent is incomplete" % path.replace("2026", "1999"))[0])

    def test_long_message_keeps_start_and_end(self):
        msg = "[inject] Will not delete /config/cross-seeds/" + "x" * 300 + ".torrent: missing metadata from filename"
        short = self.app.short_msg(msg)
        self.assertEqual(short, msg[:150] + " \u2026 " + msg[-60:])
        self.assertTrue(short.endswith("missing metadata from filename"))
        self.assertEqual(self.app.short_msg("short warning"), "short warning")
