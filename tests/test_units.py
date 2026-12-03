"""Unit tests for pieces of app.py that don't need a server."""
import importlib.util, os, sqlite3, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_app(**env):
    os.environ.update({"STATE_DIR": tempfile.mkdtemp(), "QB_URL": "http://127.0.0.1:9", **env})
    spec = importlib.util.spec_from_file_location("app_under_test", os.path.join(ROOT, "app.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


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


if __name__ == "__main__":
    unittest.main()
