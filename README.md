# Cross-seed dashboard

A small self-hosted dashboard for [cross-seed](https://www.cross-seed.org/) and qBittorrent. It answers the questions cross-seed's logs don't: what did cross-seed add, how much do those extra torrents upload, on which trackers, and are they safe to remove yet?

![Overview](screenshots/overview.jpg)

<details><summary>Dark theme</summary>

![Overview in the dark theme](screenshots/overview-dark.jpg)

</details>

*All screenshots use the built-in demo data: made-up trackers on `.example` domains and open or public-domain film titles.*

## What it shows

- **Overview:** cross-seeded torrents, what they've uploaded (all time, 7 days, now), upload per day by tracker, what's uploading now, top earners, latest finds, and progress of a running backfill.
- **Torrents:** every cross-seed with its match type, your original file, upload, and whether it has met the tracker's seeding rule yet. Filters for quiet ones, ones that owe seed time, partial matches and more.
- **Trackers:** upload per tracker, how much of each tracker's upload comes from cross-seeds, net upload towards account ratio floors, the hit rate of searches per tracker, and an editor for each tracker's name, seeding rule and ratio floor.
- **Insights:** which release types earn the most per GB, match types, a weekday × hour heat map, age and upload bands, upload by week.
- **Activity:** finds from cross-seed's log, RSS checks per day, recent warnings and errors, searches per indexer.
- **Light, dark or auto:** the switch at the top right picks the colours. Auto (the default) follows your computer or phone's light/dark setting; the choice is remembered in that browser.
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
- The only other call it makes is a once-a-day check of this project's GitHub releases, so the page can show a small "new version available" link next to the status pills. It sends nothing about you or your torrents (just a plain request for the latest release number). Set `UPDATE_CHECK=off` to stop it; demo mode never checks. The running version is shown at the bottom of the page.
- **It never sends tracker URLs, passkeys, API keys or download links to the browser.** Only tracker hostnames leave the server, and URLs in log lines are cut down to their hostname.
- A torrent counts as a cross-seed if it has cross-seed's tag (`cross-seed`), a category starting with `cross-seed` (cross-seed's default `linkCategory` is `cross-seed-link`), or a save path inside one of your `LINK_DIRS`.

## How is this different from qui or the cross-seed v7 web UI?

Fair question. There are good tools in this space already, and you may not need this one.

**[qui](https://github.com/autobrr/qui)** is a full web interface for qBittorrent (from the autobrr team). It manages your torrents across several qBittorrent instances, has rule-based automations and backups, and has its own built-in cross-seeding: RSS checks, searches of what you already seed, searches when a download finishes, autobrr announces, and hardlink or reflink modes. If you use qBittorrent and want one tool that both finds cross-seeds and manages them, qui is very likely the better choice, and you don't need the cross-seed app at all.

**cross-seed v7** is adding its own [web UI](https://webui.xseed.sh/), for running and setting up cross-seed from the browser. At the time of writing (December 2026) v7 is still a pre-release and the web UI is in early testing. Once it's stable, it will be the official way to run and configure cross-seed, and that's what most cross-seed users should reach for.

**What this dashboard is for:** it sits next to an existing cross-seed v6 + qBittorrent setup and *looks* at it. It doesn't find or add anything itself. It focuses on:

- **Results over time:** how much your cross-seeds upload, per tracker, per day and week, which release types earn the most, and which cross-seeds are safe to remove under each tracker's seeding rule.
- **cross-seed's logs in plain words:** recent warnings and errors grouped by file and reason, finds, RSS checks and searches per indexer.
- **Staying out of the way:** read-only by default, Python standard library only, one small container, no database server. It never sends tracker URLs, passkeys or API keys to the browser.

So, in short:

- Want to manage qBittorrent and cross-seed in one place? Use **qui**.
- Want the official cross-seed interface? Use the **v7 web UI** once it's released.
- Already happy with cross-seed v6 and just want a read-only view of what it's earning and what it's complaining about? That's what this is for.

Limits worth knowing: it only supports qBittorrent, it reads cross-seed's own database and logs (so it does nothing with qui's built-in cross-seeding), and it's built and tested against cross-seed v6, not v7.

## Install

You need Docker, qBittorrent, and cross-seed (v6) with its config folder somewhere on the same machine.

1. Download the compose file:
   ```bash
   mkdir crossseed-dashboard && cd crossseed-dashboard
   curl -fsSLO https://raw.githubusercontent.com/Adennn/crossseed-dashboard/main/docker-compose.yml
   ```
2. Open `docker-compose.yml` and change the three lines marked `CHANGE ME`: qBittorrent's address, its password, and the path to cross-seed's config folder (the one with `cross-seed.db` and `logs/`). Change `DASH_PASSWORD` to a password of your own too: the page warns you if it's still the example one.
3. Start it:
   ```bash
   docker compose up -d
   ```
4. Open `http://<your-server>:8095` and sign in.

If something isn't right (qBittorrent unreachable, wrong login, cross-seed's folder not mounted, no cross-seeds found), the page says so at the top in plain English, with what to change.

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

### Unraid

Add the template from **Docker → Add Container → Template repositories** with `https://github.com/Adennn/crossseed-dashboard`, or save [`unraid/crossseed-dashboard.xml`](unraid/crossseed-dashboard.xml) to `/boot/config/plugins/dockerMan/templates-user/` and pick **crossseed-dashboard** under Add Container. Fill in qBittorrent's address and password, cross-seed's appdata folder and a dashboard password. It runs as `nobody:users` (99:100) like other Unraid containers. If the page says it can't save to `/state`, run `chown -R 99:100 /mnt/user/appdata/crossseed-dashboard` in Unraid's terminal and restart the container.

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

The page lists your torrents and trackers, so don't leave it open. Pick one or more:

- **Password:** set `DASH_PASSWORD` (or `DASH_PASSWORD_FILE` for Docker secrets). One shared password; five wrong tries locks out an address for 5 minutes. Behind a reverse proxy, also set `TRUSTED_PROXIES` (see [Behind a reverse proxy](#behind-a-reverse-proxy)), otherwise everyone shares the proxy's address and one person's typos lock out everybody.
- **Your identity provider (OpenID Connect):** a "Sign in with …" button for Authentik, Authelia, Pocket ID, Keycloak, Zitadel and others. No reverse-proxy setup needed. See below.
- **Your reverse proxy's forward auth:** if you already protect apps this way, set `AUTH_HEADER` to the header that carries the user name (for example `Remote-User` or `X-authentik-username`) and `TRUSTED_PROXIES` to the proxy's IP, hostname or CIDR. Requests from anywhere else, or without the header, are refused. Make sure the proxy strips that header from incoming requests.

Password and OIDC can be used together; the login page then shows both. Sessions last `SESSION_DAYS` (30). Behind HTTPS, set `COOKIE_SECURE=1` unless your proxy sends `X-Forwarded-Proto`.

With none of these, the dashboard still runs (read-only) and prints a warning at start-up, and the Settings and Tasks tabs stay off.

#### Behind a reverse proxy

Set `TRUSTED_PROXIES` to your reverse proxy's address: an IP, a CIDR range or a hostname such as the proxy's container name (for example `traefik`, `172.18.0.0/16` or `10.0.0.2, 10.0.0.3`). Comma separated.

For requests that come from one of those addresses, the password lockout counts the visitor's own address from the `X-Forwarded-For` header instead of the proxy's. Traefik, Caddy, nginx (with `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`), Nginx Proxy Manager and SWAG all send it. The dashboard reads the header from the right and takes the first address that isn't one of your proxies, so a visitor can't dodge the lockout by sending a made-up header of their own. If there's more than one proxy in the chain (for example a CDN in front of your own proxy), list all of them.

Requests from anywhere else are counted by their own address, and the header is ignored. Without `TRUSTED_PROXIES`, the header is always ignored. The same setting is used by forward-auth sign-in above.

#### Sign in with your identity provider (OIDC)

1. In your identity provider, create an **OAuth2 / OpenID Connect** client (confidential, authorisation code flow) with this redirect URL:
   ```
   https://crossseed.example.com/oidc/callback
   ```
   (your dashboard's address plus `/oidc/callback`).
2. Add three settings to the dashboard and restart it:
   ```yaml
   OIDC_ISSUER: https://auth.example.com/application/o/crossseed/
   OIDC_CLIENT_ID: the client ID
   OIDC_CLIENT_SECRET: the client secret
   OIDC_NAME: Authentik                 # optional: the button says "Sign in with Authentik"
   ```
3. Open the dashboard and choose **Sign in with …**.

<img src="screenshots/login-oidc.jpg" width="420" alt="Login page with a Sign in with Authentik button above the password box">

**Authentik, step by step:**

1. **Applications → Applications → Create with provider.** Give it a name and a slug, for example `crossseed`.
2. Provider type **OAuth2/OpenID Connect**, client type **Confidential**, and the default authorisation flow.
3. **Redirect URIs:** `Strict`, `https://crossseed.example.com/oidc/callback`. Keep the default scopes (openid, email, profile).
4. Save. Optionally, under the application's **Policy / Group / User Bindings**, add the users or groups who may sign in.
5. Open the provider. Copy **OpenID Configuration Issuer** to `OIDC_ISSUER`, and **Client ID** and **Client Secret** (under Edit) to the dashboard.

![Authentik provider page: copy the OpenID Configuration Issuer and the Client ID](screenshots/authentik-provider.jpg)

Who gets in: everyone your provider lets through. Limit it there (for example Authentik's application bindings), or set `OIDC_ALLOWED_USERS` (user names or emails) and/or `OIDC_ALLOWED_GROUPS` (needs a `groups` claim).

Where to find the issuer URL:

| Provider | Create the client in | Issuer (`OIDC_ISSUER`) |
|---|---|---|
| Authentik | Applications → Create with provider → OAuth2/OpenID Provider | `https://auth.example.com/application/o/<app-slug>/` |
| Authelia | `identity_providers.oidc.clients` in its config (`authorization_policy`, `redirect_uris`, `scopes: [openid, profile, email, groups]`) | `https://auth.example.com` |
| Pocket ID | OIDC Clients → Add | `https://id.example.com` |
| Keycloak | Clients → Create (Client authentication on) | `https://kc.example.com/realms/<realm>` |
| Zitadel | Projects → New application → Web, "Code" | `https://<instance>.zitadel.cloud` |

The dashboard talks to the provider from inside its container, so the issuer URL must be reachable from there. If your provider uses a certificate from your own CA (for example mkcert), mount the CA's PEM file and set `OIDC_CA_FILE` to its path. It also checks the provider's `issuer` matches `OIDC_ISSUER` exactly (a trailing slash doesn't matter). If the dashboard can't work out its own address (behind some proxies), set `OIDC_REDIRECT_URL` to the exact redirect URL.

How it works: authorisation code flow with PKCE, a one-time state and nonce, and the client secret sent to the provider's token endpoint. The ID token's issuer, audience, nonce and expiry are checked; it comes straight from the provider over TLS, which OpenID Connect allows in place of checking its signature. The user name comes from `preferred_username` (then email, then subject).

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
| `AUTH_HEADER` | | Forward-auth sign-in (with `TRUSTED_PROXIES`) |
| `TRUSTED_PROXIES` | | Your reverse proxy's IP, CIDR or hostname (comma separated). The password lockout then reads the visitor's address from `X-Forwarded-For`; also needed for forward-auth sign-in |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` (`_FILE`) | | OpenID Connect sign-in |
| `OIDC_NAME` | `your identity provider` | Text on the sign-in button |
| `OIDC_ALLOWED_USERS`, `OIDC_ALLOWED_GROUPS` | | Limit who can sign in (comma separated) |
| `OIDC_SCOPES` | `openid profile email` | Add `groups` if your provider needs it for group checks |
| `OIDC_REDIRECT_URL` | from the request | Override the redirect URL |
| `OIDC_CA_FILE` | | Extra CA certificate (PEM) for a provider with a private certificate |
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
| `CROSSSEED_TZ` | `UTC` | The time zone cross-seed writes its logs in (set it if your cross-seed container has `TZ`) |
| `UPDATE_CHECK` | `on` | `off` stops the once-a-day check for a newer release on GitHub |
| `PORT` | `8095` | Listen port |
| `DEMO` | | `1` for demo data |

## Settings and tasks (optional)

The Tasks and Settings tabs can run cross-seed jobs and change `config.js`. The dashboard itself **cannot** do either: it has no Docker access and can't read `config.js`. It only drops a request file into its state folder. A separate helper, `crossseed-ctl.py`, picks requests up, checks them, applies them and reports back:

- Only a fixed list of settings can be changed, each with types and limits, including cross-seed's own rules (delay ≥ 30 s, RSS ≥ 10 minutes, search cadence ≥ 1 day, `excludeOlder` 2–5× `excludeRecentSearch`). Anything holding a password or key (`torrentClients`, `sonarr`, `radarr`, `notificationWebhookUrls`, `apiKey`, `host`, `port`) is shown redacted and can't be changed.
- Before a settings change it backs up `config.js` (`config.js.bak-YYYYMMDD-HHMMSS-dash`, keeps 20), writes the new one, restarts cross-seed and waits for "Your configuration is valid!". If cross-seed rejects it, the backup goes back and cross-seed is restarted again. **Comments in `config.js` are not kept** (it's rewritten as `module.exports = {…}`). Settings set by code, such as `blockList: require("./list.json")`, are kept as code and shown locked in the page.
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

- The dashboard runs as uid 1001 (99 with the Unraid template) with a read-only root filesystem, no capabilities and `no-new-privileges`. Run it as a different user from cross-seed so it can't read `config.js` (cross-seed keeps that file at mode 600).
- Changes need a sign-in, a same-origin `Origin`, a custom `X-Requested-With` header and a JSON body (CSRF protection).
- The page loads the Fredoka font from Google Fonts. Remove the three `fonts.googleapis.com` / `fonts.gstatic.com` lines from `index.html` and `login.html` if you'd rather not; it falls back to the system font.

Found a security problem? Please report it privately, not in a public issue. See [SECURITY.md](SECURITY.md).

## Bugs and ideas

[Open an issue](https://github.com/Adennn/crossseed-dashboard/issues/new/choose) for a bug or an idea. For bugs, the messages at the top of the page and the container log (`docker logs crossseed-dash`) help most. Please leave out passwords, API keys, passkeys and tracker URLs.

## Not affiliated

This is a community project. It isn't part of cross-seed, qBittorrent or Prowlarr.

## Development

Run the tests with `python3 -m unittest discover -s tests` (Python 3.9+, no extra packages). Try the page with `DEMO=1 STATIC_DIR=. STATE_DIR=/tmp/xsdash python3 app.py`.

## Changes

See [CHANGELOG.md](CHANGELOG.md).

## Licence

MIT. See [LICENSE](LICENSE).
