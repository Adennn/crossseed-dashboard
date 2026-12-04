# Security policy

## Reporting a problem

If you find a security problem, such as a way to get past the sign-in, to see passkeys, API keys or tracker URLs in the browser, or to make the Settings and Tasks helper do something it shouldn't, please report it privately:

1. Go to the [Security tab](https://github.com/Adennn/crossseed-dashboard/security) of this repository.
2. Choose **Report a vulnerability** ([direct link](https://github.com/Adennn/crossseed-dashboard/security/advisories/new)).
3. Describe what you found and how to reproduce it. Use made-up data: don't include your own passwords, keys, tracker URLs or domains.

Please don't open a public issue for it. Only the maintainer can see the report. I'll reply as soon as I can, usually within a week, and fix it before the details are made public. You'll be credited in the advisory unless you'd rather not be.

## Supported versions

Only the latest release gets fixes. Update with `docker compose pull && docker compose up -d` (or **Re-pull image** in Portainer, or **Check for updates** in Unraid).

## What's in scope

- The dashboard (`app.py`, `index.html`, `login.html`) and the optional helper (`crossseed-ctl.py`).
- The published image `ghcr.io/adennn/crossseed-dashboard` and the example compose, Portainer and Unraid files.

Problems in cross-seed, qBittorrent, Prowlarr or your identity provider should go to those projects.

## Good to know

- The helper for the Settings and Tasks tabs is given the Docker socket, which is root-level access to the host. That is documented and is why those tabs are off by default; it isn't a vulnerability on its own. A way to make the helper act on a request it should have refused would be.
- The dashboard is meant to sit on your own network or behind a reverse proxy with a sign-in. See [Security notes](README.md#security-notes) in the README.
