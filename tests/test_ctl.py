"""Unit tests for crossseed-ctl.py (no Docker needed)."""
import importlib.util, json, os, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "PROWLARRKEY123456"


def load(cs_dir, state):
    os.environ["CROSSSEED_CONFIG_DIR"], os.environ["STATE_DIR"] = cs_dir, state
    spec = importlib.util.spec_from_file_location("ctl_under_test", os.path.join(ROOT, "crossseed-ctl.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


CFG = {"torznab": ["http://prowlarr:9696/3/api?apikey=%s" % KEY, "http://prowlarr:9696/7/api?apikey=%s" % KEY,
                   "https://other.example/torznab/api?apikey=OTHERKEY99"],
       "dataDirs": ["/data/movies", "/data/tv"], "delay": 30, "excludeRecentSearch": "3 days", "excludeOlder": "2 weeks",
       "searchCadence": "1 day", "matchMode": "flexible",
       "torrentClients": ["qbittorrent:http://admin:QBPASSWORD@qbittorrent:8080"], "sonarr": ["http://sonarr:8989/?apikey=SONARRKEY77"]}


class Ctl(unittest.TestCase):
    def setUp(self):
        self.cs = tempfile.mkdtemp(); self.st = tempfile.mkdtemp()
        with open(os.path.join(self.cs, "config.js"), "w") as f:
            f.write('"use strict";\nmodule.exports = {\n    // keep me\n    delay: 30,\n    blockList: require("./list.json"),\n'
                    '    torznab: ["http://prowlarr:9696/3/api?apikey=%s"],\n};\n' % KEY)
        self.m = load(self.cs, self.st)

    def v(self, changes, plist=None):
        return self.m.validate(changes, CFG, KEY, plist)

    def test_durations(self):
        for s, ms in (("30 minutes", 1.8e6), ("1 day", 8.64e7), ("2 weeks", 1.2096e9), ("500ms", 500), ("1.5 hours", 5.4e6)):
            self.assertEqual(self.m.dur_ms(s), ms, s)
        for s in ("", "soon", "10 parsecs", "-1 day", None):
            self.assertIsNone(self.m.dur_ms(s), s)

    def test_limits(self):
        bad = [{"delay": 5}, {"delay": "30"}, {"delay": True}, {"rssCadence": "5 minutes"}, {"searchCadence": "1 hour"},
               {"matchMode": "loose"}, {"fuzzySizeThreshold": 2}, {"linkCategory": "a;rm -rf /"}, {"apiKey": "x"},
               {"torrentClients": []}, {"notAThing": 1}, {"excludeOlder": "1 day"}, {"dataDirs": ["relative/path"]},
               {"dataDirs": ["/data/../etc"]}, {"blockList": "notalist"}, {}, {"seasonFromEpisodes": 0.5}]
        for c in bad:
            with self.assertRaises(ValueError, msg=c): self.v(c)
        new, said = self.v({"delay": 60, "matchMode": "partial", "seasonFromEpisodes": 0.5})
        self.assertEqual((new["delay"], new["matchMode"]), (60, "partial"))
        new, said = self.v({"delay": {"$default": True}})
        self.assertNotIn("delay", new)

    def test_torznab_rebuilt_with_existing_key(self):
        new, _ = self.v({"torznab": [3, 9]}, plist=[{"id": 3}, {"id": 9}])
        self.assertEqual(new["torznab"], ["https://other.example/torznab/api?apikey=OTHERKEY99",
                                          "http://prowlarr:9696/3/api?apikey=%s" % KEY, "http://prowlarr:9696/9/api?apikey=%s" % KEY])
        with self.assertRaises(ValueError): self.v({"torznab": [42]}, plist=[{"id": 3}])
        with self.assertRaises(ValueError): self.v({"torznab": ["3"]}, plist=[{"id": 3}])
        with self.assertRaises(ValueError): self.v({"torznab": []}, plist=[{"id": 3}])
        self.assertEqual(self.m.torznab_ids(CFG), [{"id": 3}, {"id": 7}, {"external": "other.example"}])

    def test_prowlarr_with_url_base(self):
        cfg = {"torznab": ["https://idx.example/prowlarr/12/api?apikey=K1234"]}
        self.assertEqual(self.m.prowlarr_parts(cfg["torznab"][0]), ("https://idx.example/prowlarr", 12, "K1234"))
        self.assertEqual(self.m.torznab_url("https://idx.example/prowlarr", 5, "K1234"), "https://idx.example/prowlarr/5/api?apikey=K1234")

    def test_code_settings_survive_a_rewrite(self):
        self.assertEqual(self.m.code_keys(), {"blockList": 'require("./list.json")'})
        with self.assertRaises(ValueError): self.v({"blockList": []})
        new, _ = self.m.validate({"delay": 90}, {"delay": 30, "blockList": ["frozen"], "torznab": []}, KEY, None)
        bak = self.m.write_config(new, "test")
        body = open(os.path.join(self.cs, "config.js")).read()
        self.assertIn('"blockList": require("./list.json")', body)
        self.assertIn('"delay": 90', body)
        self.assertNotIn("frozen", body)
        self.assertTrue(os.path.exists(bak))
        self.assertEqual(oct(os.stat(os.path.join(self.cs, "config.js")).st_mode & 0o777), "0o600")

    def test_backups_are_rotated(self):
        import time
        for i in range(25):
            self.m.write_config({"delay": 30 + i}, "n%d" % i)
        n = len(__import__("glob").glob(self.m.CFG + ".bak-*-dash"))
        self.assertEqual(n, 20)      # every save gets its own backup, even within one second; only 20 are kept

    def test_secrets_scrubbed(self):
        self.m.SECRETS = self.m.secrets_of(CFG)
        out = self.m.scrub("fail http://prowlarr:9696/3/api?apikey=%s then QBPASSWORD and SONARRKEY77 and passkey=abcd&x=1" % KEY)
        for s in (KEY, "QBPASSWORD", "SONARRKEY77", "abcd"):
            self.assertNotIn(s, out)
        self.assertIn("prowlarr:9696", out)
        self.assertEqual(self.m.host_only("qbittorrent:readonly:http://u:p@qb:8080"), "qbittorrent (read-only) · qb:8080")

    def test_webhook_path_must_be_in_data_dirs(self):
        for p in ("/etc/passwd", "/data/movies/../../etc", "relative", "", "/data/moviesX/a", "/data/movies/a\nb"):
            with self.assertRaises(ValueError, msg=p): self.m.handle({"kind": "webhook", "path": p}, CFG, KEY, [])

    def test_backfill_validation(self):
        for req in ({"kind": "backfill", "indexers": [], "delay": 60}, {"kind": "backfill", "indexers": [99], "delay": 60},
                    {"kind": "backfill", "indexers": [3], "delay": 5}, {"kind": "backfill", "indexers": ["3"], "delay": 60}):
            self.m.search_running = lambda: False
            with self.assertRaises(ValueError, msg=req): self.m.handle(req, CFG, KEY, [])

    def test_health_check(self):
        import subprocess
        env = dict(os.environ, CROSSSEED_CONFIG_DIR=self.cs, STATE_DIR=self.st)
        run = lambda: subprocess.run([sys.executable, os.path.join(ROOT, "crossseed-ctl.py"), "--health"], env=env, capture_output=True).returncode
        self.assertEqual(run(), 1)
        os.makedirs(os.path.join(self.st, "ctl"), exist_ok=True)
        open(os.path.join(self.st, "ctl", "status.json"), "w").write("{}")
        self.assertEqual(run(), 0)
        os.utime(os.path.join(self.st, "ctl", "status.json"), (1, 1))
        self.assertEqual(run(), 1)

    def test_unknown_requests(self):
        for req in ({"kind": "job", "name": "rm"}, {"kind": "nope"}, {"kind": "retry-remove", "name": "../config.js"},
                    {"kind": "retry-remove", "name": "x.torrent"}):
            self.m.search_running = lambda: False
            with self.assertRaises(ValueError, msg=req): self.m.handle(req, CFG, KEY, [])


if __name__ == "__main__":
    unittest.main()
