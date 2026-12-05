# Changelog

## 1.5.4
- The page now shows which version you're running (bottom of the page), and a small "vX.Y.Z available" link next to the status pills when a newer release is out. The dashboard asks GitHub's releases page once a day; if GitHub can't be reached it says nothing and tries again later. Set `UPDATE_CHECK=off` to turn the check off. Demo mode never checks.
- New dark theme. A switch at the top right picks Auto, Light or Dark. Auto is the default and follows your computer or phone's light/dark setting, changing straight away when that does. The choice is remembered in each browser, and the sign-in page follows it too. Charts, the heat map, alerts, tags, Settings and Tasks all have dark colours, checked for readable contrast.
- Fixed: warnings of every kind are grouped by their whole message (numbers aside) instead of only the first 110 characters, so long warnings that differ near the end are no longer merged. Warnings over 220 characters show their start and end, so the reason at the end stays visible.
- The "Leftover .torrent" alert now says plainly that the torrent is already in qBittorrent and that cross-seed can't tidy up its saved .torrent because the file name is missing the tracker tag.
- Alerts show a torrent's plain name, without cross-seed's `[movie][Tracker]` prefix or `[hash...]` suffix.
- Fixed: if the dashboard couldn't write to its data folder (for example an Unraid appdata folder owned by root), signing in failed with "PermissionError" and the page never said why. Sign-in now works anyway (sessions last until the next restart), and the page and container log say which `chown` command fixes the folder.

## 1.5.3
- Fixed: behind a reverse proxy every visitor shared the proxy's address, so five wrong passwords locked everyone out of the password login for 5 minutes. Set `TRUSTED_PROXIES` to your proxy's IP, CIDR or container name and the lockout counts each visitor's own address from `X-Forwarded-For`. The header is only read on requests from those addresses, right to left, so visitors can't fake their way past it. Without `TRUSTED_PROXIES` nothing changes.
- Old lockout entries are cleared out when there are many, so they can't fill memory.
- Fixed: cross-seed warnings about the same file were merged into one when the file name was long, so the alert's label came from whichever warning happened first. A leftover .torrent that cross-seed retried every hour showed as "still incomplete" on every retry. Warnings are now grouped by file and reason, so each reason gets its own alert.
- New "Leftover .torrent" alert for cross-seed's "missing metadata from filename" retries: it's harmless, and the retries stop once you delete that .torrent from cross-seed's `cross-seeds` folder. Like the "Waiting to inject" alert, it goes away 24 hours after the last retry.
- The page and the container log now warn if `DASH_PASSWORD` is still `pick-a-password` from the example compose file.
- Security policy (report problems privately), a feature idea form for issues, and Dependabot to keep GitHub Actions and the Python base image up to date.
- The image is now built on Python 3.13.18 (was 3.13.1), with the latest security fixes.

## 1.5.2
- The Settings and Tasks helper has its own health check (`crossseed-ctl.py --health`). Before, it inherited the dashboard's web check and always showed as unhealthy. Add the `healthcheck:` lines to your compose file if you run the helper.

## 1.5.1
- Demo mode no longer shows a "Nothing is mounted" warning.

## 1.5.0
- Automated tests (49) run on every push: sign-in, OIDC (including tampered tokens), CSRF checks, tracker editor, the settings helper's rules, setup check and awkward data (HTML in names, empty or broken databases).
- Fixed: a login or request body that wasn't a JSON object dropped the connection instead of answering.
- Fixed: two settings saves within one second overwrote the older config.js backup.
- Upload snapshots are thinned out over time (all for 14 days, then hourly, then daily after 120 days), so big libraries stay fast.
- `CROSSSEED_TZ`: set it if your cross-seed container has a TZ, so Activity times are right.
- Trackers on two-part domains (`.co.uk`, `.com.au`, ...) are no longer merged together.
- The page sends you to the login page when your session ends, and works behind a reverse-proxy sub-path.
- Upload speeds over 1 GB/s show as GB/s.

## 1.4.0
- Setup check: problems such as an unreachable qBittorrent, a wrong login, a missing cross-seed.db or no cross-seeds found are shown at the top of the page in plain English, with how to fix them.
- Unraid template (`unraid/crossseed-dashboard.xml`).
- Bug-report template and this changelog.

## 1.3.2
- Settings tab shows settings that config.js sets with code as read-only text.

## 1.3.1
- The Settings and Tasks helper keeps settings written as code (for example `blockList: require("./list.json")`) when it rewrites config.js, instead of freezing them.

## 1.3.0
- Sign in with your identity provider (OpenID Connect): Authentik, Authelia, Pocket ID, Keycloak, Zitadel and others. Works alongside the password.

## 1.2.0
- Prebuilt multi-arch image on GHCR, a ready-to-edit `docker-compose.yml` and a Portainer stack file.
- "Bigger torrents must seed longer" switch replaces the AvistaZ formula dropdown.

## 1.1.0
- Tracker settings editor on the Trackers tab.

## 1.0.0
- First release.
