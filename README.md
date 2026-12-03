# Cross-seed dashboard

A small self-hosted dashboard for [cross-seed](https://www.cross-seed.org/) and qBittorrent. It answers the questions cross-seed's logs don't: what did cross-seed add, how much do those extra torrents upload, on which trackers, and are they safe to remove yet?

![Overview](screenshots/overview.jpg)

*All screenshots use the built-in demo data: made-up trackers on `.example` domains and open or public-domain film titles.*

## What it shows

- **Overview:** cross-seeded torrents, what they've uploaded (all time, 7 days, now), upload per day by tracker, what's uploading now, top earners, latest finds, and progress of a running backfill.
- **Torrents:** every cross-seed with its match type, your original file, upload, and whether it has met the tracker's seeding rule yet. Filters for quiet ones, ones that owe seed time, partial matches and more.
- **Trackers:** upload per tracker, how much of each tracker's upload comes from cross-seeds, net upload towards account ratio floors, the hit rate of searches per tracker, and an editor for each tracker's name, seeding rule and ratio floor.
- **Insights:** which release types earn the most per GB, match types, a weekday × hour heat map, age and upload bands, upload by week.
- **Activity:** finds from cross-seed's log, RSS checks per day, recent warnings and errors, searches per indexer.
- **Tasks and Settings (optional, off by default):** run cross-seed jobs (RSS, search, inject, clean-up, one title, backfill on chosen indexers) and change common `config.js` settings from the page. See [Settings and tasks](#settings-and-tasks-optional).

| Torrents | Trackers |
|---|---|
| ![Torrents](screenshots/torrents.jpg) | ![Trackers](screenshots/trackers.jpg) |
| **Insights** | **Activity** |
| ![Insights](screenshots/insights.jpg) | ![Activity](screenshots/activity.jpg) |
| **Tracker settings** | |
| ![Tracker settings](screenshots/tracker-settings.jpg) | |
| **Tasks** | **Settings** |
| ![Tasks](screenshots/tasks.jpg) | ![Settings](screenshots/settings.jpg) |

## How it works

- Python standard library only, one small container, no database server.
- **Read-only** towards everything: it reads qBittorrent's Web API (only `torrents/info` and `transfer/info`), and cross-seed's `cross-seed.db` and `logs/` through a read-only mount.
- It keeps its own upload snapshots every 30 minutes (SQLite in a volume), so per-day and per-week numbers build up from the day you start it.
- **It never sends tracker URLs, passkeys, API keys or download links to the browser.** Only tracker hostnames leave the server, and URLs in log lines are cut down to their hostname.
- A torrent counts as a cross-seed if it has cross-seed's tag (`cross-seed`), a category starting with `cross-seed` (cross-seed's default `linkCategory` is `cross-seed-link`), or a save path inside one of your `LINK_DIRS`.

## Install

You need Docker, qBittorrent, and cross-seed (v6) with its config folder somewhere on the same machine.

1. Download the compose file:
   ```bash
   mkdir crossseed-dashboard && cd crossseed-dashboard
   curl -fsSLO https://raw.githubusercontent.com/Adennn/crossseed-dashboard/main/docker-compose.yml
   ```
2. Open `docker-compose.yml` and change the three lines marked `CHANGE ME`: qBittorrent's address, its password, and the path to cross-seed's config folder (the one with `cross-seed.db` and `logs/`). Pick a `DASH_PASSWORD` too.
3. Start it:
   ```bash
   docker compose up -d
   ```
4. Open `http://<your-server>:8095` and sign in.

Upload history builds up from the first snapshot, so the "last 7 days" numbers are complete after a week. Set up tracker names and seeding rules on the **Trackers** tab.

**Updating:** `docker compose pull && docker compose up -d`. Images are published for amd64 and arm64 (Raspberry Pi 4/5, Apple silicon) as `ghcr.io/adennn/crossseed-dashboard`, tagged `latest`, each version (e.g. `1.2.0`) and `edge` (the main branch).

**qBittorrent in Docker?** Put the dashboard on the same Docker network (uncomment `networks:` in the compose file) and use its container name in `QB_URL`, for example `http://qbittorrent:8080`. If qBittorrent runs behind gluetun or another VPN container, use that container's name instead.

**cross-seed links into a folder?** If you use `linkDirs`, add `LINK_DIRS` (as qBittorrent sees the path, e.g. `/data/cross-seed`) so the Torrents tab shows which indexer each cross-seed came from.

### Portainer

1. **Stacks → Add stack**, name it `crossseed-dash`, choose **Web editor**.
2. Paste the contents of [`portainer-stack.yml`](portainer-stack.yml).
3. Under **Environment variables**, switch to **Advanced mode** and paste, with your own values:
   ```
   QB_URL=http://192.168.1.10:8080
   QB_USER=admin
   QB_PASS=your-qbittorrent-password
   DASH_PASSWORD=pick-a-password
   CROSSSEED_CONFIG=/path/to/cross-seed/config
   ```
   Optional: `PORT` (default 8095), `LINK_DIRS`, `TZ`.
4. **Deploy the stack**, then open `http://<your-server>:8095`.

If a required value is missing, Portainer refuses to deploy and names it. Passwords stay in Portainer's stack variables rather than in the YAML. Or choose **Repository** instead of Web editor, with URL `https://github.com/Adennn/crossseed-dashboard` and compose path `portainer-stack.yml`, and Portainer can pull updates to the file for you.

To update: open the stack and choose **Update the stack** with **Re-pull image** on.

### Try it first with demo data

```bash
docker run --rm -p 8095:8095 -e DEMO=1 ghcr.io/adennn/crossseed-dashboard:latest
```

Open http://localhost:8095. Made-up trackers and films; nothing real is read or changed, and the Tasks and Settings tabs only pretend.

### Build it yourself

```bash
git clone https://github.com/Adennn/crossseed-dashboard.git && cd crossseed-dashboard
docker build -t crossseed-dashboard:local .
```

Then use `image: crossseed-dashboard:local` in the compose file. Without Docker: `DEMO=1 STATIC_DIR=. STATE_DIR=/tmp/xsdash python3 app.py` (Python 3.9+).

### Sign-in

The page lists your torrents and trackers, so don't leave it open. Pick one:

- **Built-in login:** set `DASH_PASSWORD` (or `DASH_PASSWORD_FILE` for Docker secrets). One shared password, a signed cookie that lasts `SESSION_DAYS` (30), five wrong tries locks out an address for 5 minutes. Behind HTTPS, set `COOKIE_SECURE=1` unless your proxy sends `X-Forwarded-Proto`.
- **Your reverse proxy's forward auth** (Authelia, Authentik, oauth2-proxy, Caddy/Traefik forward_auth…): set `AUTH_HEADER` to the header that carries the user name (for example `Remote-User` or `X-authentik-username`) and `TRUSTED_PROXIES` to the proxy's IP, hostname or CIDR. Requests from anywhere else, or without the header, are refused. Make sure the proxy strips that header from incoming requests.

With neither, the dashboard still runs (read-only) and prints a warning at start-up, and the Settings and Tasks tabs stay off.

### Tracker settings (optional)

Gives trackers proper names and lets the dashboard check seeding rules. Edit them on the **Trackers** tab under "Tracker settings" (needs a sign-in; trackers seen in qBittorrent or cross-seed are offered with one click). The page saves them to `STATE_DIR/trackers.json`, keeping the previous version as `trackers.json.bak`. Until the first save it reads `TRACKERS_FILE`, so you can also start from a file.

The file format, where keys are the tracker's domain (the last two labels of its announce host, for example `tracker.example.org` → `example.org`):

```json
{
  "trackers": {
    "example.org": {
      "name": "Example",
      "aliases": ["example-announce.net"],
      "seed_days": 6,
      "ratio": 1.0,
      "bonus_points": true,
      "ratio_floor": 0.5
    }
  }
}
```

- `seed_days` / `ratio`: the hit-and-run rule. A cross-seed has "met" it once it has seeded that long **or** reached that ratio. Add your own safety margin.
- `formula: "size"` (the "Bigger torrents must seed longer" switch in the editor): for trackers whose seed time depends on the torrent's size. It's 72 hours for anything up to 1 GB, then 2 more hours per GB up to 50 GB, then it grows more slowly (100 × ln(size in GB) − 219.2 hours), plus 1 day of margin. With the margin: 1 GB needs 4 days, 10 GB 4.8 days, 50 GB 8.2 days, 100 GB 11 days. This matches the AvistaZ network's rule (AvistaZ, CinemaZ, PrivateHD). When it's on, `seed_days` is ignored. `"avistaz"` is accepted as an older name for it.
- `ratio_floor`: the account ratio below which the tracker restricts you. These trackers get a "Ratio help" card showing the net upload cross-seeds have added.
- `bonus_points`: shown as a hint that seeding past the rule still earns something.

Rules change; check each tracker's own rules page.

### All environment variables

| Variable | Default | What it does |
|---|---|---|
| `QB_URL`, `QB_USER`, `QB_PASS` | `http://qbittorrent:8080` | qBittorrent Web UI |
| `DASH_PASSWORD`, `DASH_PASSWORD_FILE` | | Built-in login |
| `AUTH_HEADER`, `TRUSTED_PROXIES` | | Forward-auth sign-in |
| `SESSION_DAYS` | `30` | How long the built-in login lasts |
| `COOKIE_SECURE` | | `1` to mark the cookie Secure |
| `CONTROL` | `off` | `on` enables the Settings and Tasks tabs (needs a sign-in) |
| `PUBLIC_ORIGIN` | | e.g. `https://crossseed.example.com`; otherwise the Origin must match the Host header |
| `CROSSSEED_CONFIG_DIR` | `/cross-seed` | Where cross-seed's config folder is mounted |
| `TRACKERS_FILE` | `/config/trackers.json` | Tracker names and rules |
| `STATE_DIR` | `/state` | Snapshots, sign-in secret, request queue |
| `XSEED_TAGS` | `cross-seed` | Comma-separated tags that mark a cross-seed |
| `XSEED_CATEGORY_PREFIX` | `cross-seed` | Category prefix that marks a cross-seed |
| `LINK_DIRS` | | cross-seed's `linkDirs` as qBittorrent sees them |
| `DATA_DIRS` | | cross-seed's `dataDirs`, for the "search one title" picker |
| `HIDE_INDEXERS` | | Regex of indexer names to leave off the page |
| `SNAP_SECONDS` | `1800` | Snapshot interval |
| `PORT` | `8095` | Listen port |
| `DEMO` | | `1` for demo data |

## Settings and tasks (optional)

The Tasks and Settings tabs can run cross-seed jobs and change `config.js`. The dashboard itself **cannot** do either: it has no Docker access and can't read `config.js`. It only drops a request file into its state folder. A separate helper, `crossseed-ctl.py`, picks requests up, checks them, applies them and reports back:

- Only a fixed list of settings can be changed, each with types and limits, including cross-seed's own rules (delay ≥ 30 s, RSS ≥ 10 minutes, search cadence ≥ 1 day, `excludeOlder` 2–5× `excludeRecentSearch`). Anything holding a password or key (`torrentClients`, `sonarr`, `radarr`, `notificationWebhookUrls`, `apiKey`, `host`, `port`) is shown redacted and can't be changed.
- Before a settings change it backs up `config.js` (`config.js.bak-YYYYMMDD-HHMMSS-dash`, keeps 20), writes the new one, restarts cross-seed and waits for "Your configuration is valid!". If cross-seed rejects it, the backup goes back and cross-seed is restarted again. **Comments in `config.js` are not kept** (it's rewritten as `module.exports = {…}`).
- It refuses a change if `config.js` changed since the page loaded, and refuses restarts while a backfill is running.
- Indexers are picked from Prowlarr; the helper rebuilds the torznab URLs with the Prowlarr API key already in your config. Torznab URLs that aren't Prowlarr's are kept as they are.
- Backfill runs `cross-seed search --torznab <picked> --no-exclude-older --delay N` inside the container and restarts cross-seed when it finishes (or is stopped).
- Everything it publishes back to the page has keys, passwords and URLs scrubbed out.

### ⚠️ The trade-off

The helper needs to `docker exec`, `docker restart` and `docker logs` the cross-seed container. **Access to the Docker socket is equivalent to root on the host.** The dashboard container never gets it; only the helper does, and the helper only acts on validated requests from the queue. If that's more than you want, leave `CONTROL=off`: everything else works without it.

### Turn it on

1. Keep a sign-in (above) and add `CONTROL: "on"` to the dashboard's `environment:`.
2. Uncomment the `crossseed-ctl` service at the bottom of `docker-compose.yml` (same image, runs as root with the Docker socket and cross-seed's config folder mounted read-write), then `docker compose up -d`.
3. If cross-seed runs as a specific user, set `CROSSSEED_EXEC_USER` (for example `1000:1000`). If your container isn't called `cross-seed`, set `CROSSSEED_CONTAINER`. The helper keeps `config.js`'s owner when it rewrites it.

Prefer cron on the host instead of a sidecar? Run the helper there with the same environment variables pointing at host paths, once a minute (each run polls for about a minute):

```cron
* * * * * flock -n /tmp/crossseed-ctl.lock env CROSSSEED_CONFIG_DIR=/srv/cross-seed/config STATE_DIR=/var/lib/docker/volumes/crossseed-dashboard_dash-state/_data python3 /opt/crossseed-dashboard/crossseed-ctl.py
```

## Security notes

- The dashboard runs as uid 1001 with a read-only root filesystem, no capabilities and `no-new-privileges`. Run it as a different user from cross-seed so it can't read `config.js` (cross-seed keeps that file at mode 600).
- Changes need a sign-in, a same-origin `Origin`, a custom `X-Requested-With` header and a JSON body (CSRF protection).
- The page loads the Fredoka font from Google Fonts. Remove the three `fonts.googleapis.com` / `fonts.gstatic.com` lines from `index.html` and `login.html` if you'd rather not; it falls back to the system font.

## Not affiliated

This is a community project. It isn't part of cross-seed, qBittorrent or Prowlarr.

## Licence

MIT. See [LICENSE](LICENSE).
