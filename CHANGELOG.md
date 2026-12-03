# Changelog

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
