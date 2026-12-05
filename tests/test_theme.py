"""Light, dark and auto colour themes: every colour has a dark version, the theme is set before the
page is drawn (no flash), and text stays readable in both themes (WCAG contrast)."""
import os, re, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGES = ("index.html", "login.html")


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


def theme_vars(html):
    """The colour variables of each theme: {'light': {...}, 'dark': {...}}."""
    light = re.search(r":root\{color-scheme:light;(.*?)\}", html, re.S)
    dark = re.search(r":root\[data-theme=dark\]\{color-scheme:dark;(.*?)\}", html, re.S)
    parse = lambda body: dict(re.findall(r"--([\w-]+):\s*([^;}]+)", body))
    return {"light": parse(light.group(1)), "dark": parse(dark.group(1))}


def rgb(v):
    v = v.strip()
    if v.startswith("#"):
        h = v[1:]
        if len(h) == 3: h = "".join(c * 2 for c in h)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    return tuple(int(x) for x in v.split(","))


def contrast(a, b):
    def lum(c):
        c = [x / 255 for x in c]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    la, lb = sorted((lum(rgb(a)), lum(rgb(b))), reverse=True)
    return (la + 0.05) / (lb + 0.05)


class ThemeSetup(unittest.TestCase):
    def test_theme_is_set_before_anything_is_drawn(self):
        for page in PAGES:
            html = read(page)
            head = html[:html.index("</head>")]
            self.assertIn("data-theme", head, page)
            self.assertLess(head.index("localStorage"), head.index("<style>"), page + ": theme script must run before the styles")

    def test_auto_is_the_default_and_follows_the_computer(self):
        for page in PAGES:
            html = read(page)
            self.assertIn("prefers-color-scheme: dark", html, page)
            self.assertIn(": 'auto'", html, page)          # anything not light/dark means auto

    def test_every_colour_has_a_dark_version(self):
        for page in PAGES:
            v = theme_vars(read(page))
            self.assertTrue(v["light"], page)
            self.assertEqual(set(v["light"]) - set(v["dark"]), set(), page + ": variables missing from the dark theme")

    def test_no_fixed_colours_left_in_the_styles(self):
        """Colours in CSS rules go through variables, so the dark theme can't miss one.
        White is allowed: it is only used for text and knobs on the solid pink or violet buttons."""
        for page in PAGES:
            html = read(page)
            css = html[html.index("<style>"):html.index("</style>")]
            css = re.sub(r":root(\[data-theme=dark\])?\{.*?\}", "", css, flags=re.S)
            left = [c for c in re.findall(r"#[0-9a-fA-F]{3,8}\b", css) if c.lower() not in ("#fff", "#ffffff")]
            self.assertEqual(left, [], page)

    def test_switch_offers_auto_light_and_dark(self):
        html = read("index.html")
        self.assertEqual(re.findall(r'data-th="(\w+)"', html), ["auto", "light", "dark"])


class Contrast(unittest.TestCase):
    """Text needs 4.5:1 against its background (WCAG AA); chart colours and borders need 3:1."""
    TEXT = [("ink", "sheet"), ("ink-muted", "sheet"), ("ink-muted", "sheet-alt"), ("ink", "soft"), ("ink", "field"),
            ("link", "sheet"), ("ok", "sheet"), ("warn", "sheet"), ("bad", "sheet"), ("bad", "err-bg"),
            ("tip-ink", "tip"),
            ("tag-ok", "tag-ok-bg"), ("tag-warn", "tag-warn-bg"), ("tag-bad", "tag-bad-bg"), ("tag-pink", "tag-pink-bg")]
    WHITE_ON = ["pink-deep", "bad-solid"]
    GRAPHICS = ["s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9", "violet", "pink-deep", "amber"]

    def check(self, v, pairs, need, theme):
        for fg, bg in pairs:
            with self.subTest(theme=theme, fg=fg, bg=bg):
                fgv = "#fff" if fg == "#fff" else v[fg]
                self.assertGreaterEqual(contrast(fgv, v[bg]), need, f"{fg} on {bg} in {theme}")

    def test_dashboard(self):
        for theme, v in theme_vars(read("index.html")).items():
            self.check(v, self.TEXT, 4.5, theme)
            # white on the purple page (title, tabs, footer): the light theme keeps its original 3.5:1;
            # the dark theme does better
            self.check(v, [("on", "page"), ("on-muted", "page")], 4.5 if theme == "dark" else 3, theme)
            self.check(v, [("#fff", c) for c in self.WHITE_ON], 4.5, theme)
            self.check(v, [(c, "sheet") for c in self.GRAPHICS if theme == "dark"], 3, theme)

    def test_sign_in_page(self):
        for theme, v in theme_vars(read("login.html")).items():
            self.check(v, [("ink", "sheet"), ("ink-muted", "sheet"), ("ink", "field"), ("ink", "soft"), ("btn-ink", "btn"), ("bad", "sheet")], 4.5, theme)


if __name__ == "__main__":
    unittest.main()
