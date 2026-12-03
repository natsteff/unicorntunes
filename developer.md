# Develop UnicornTunes

For installation and operation, see the [README](README.md) and [deployment guide](DEPLOY.md).

## Architecture

<p align="center">
  <img src="docs/architecture.svg" alt="Browsers connect to the Docker web app; Spotify streams to Soloist and restricted SSH controls MPD on the separate playback device, which outputs to the speakers." width="440">
</p>

The Python web server manages request scheduling, guest and host sessions, Spotify Web API control, and SQLite persistence. Spotify streams directly to the paired Connect device. The optional restricted SSH agent controls MPD, local-library indexing, and supported device maintenance. The browser uses HTTP polling. The Docker web server and browser do not output music.

## Development and troubleshooting CLI

The product runs through the Docker web interface. `foxtunes.py` remains an optional OAuth/diagnostic utility, with a separate database for its older CLI request experiments. Do not run its playback experiments against an active web session.

For local source development, use Python 3.11+ (the image uses Python 3.12):

```sh
python3 -m pip install -r requirements.txt
python3 web_server.py
python3 -m unittest discover -s tests -v
```

The source server binds to `http://127.0.0.1:8863` by default; `/host` is the host desk. It needs configured Spotify credentials for real catalog access. Optional CLI setup/login remains available through `python3 foxtunes.py setup` and `python3 foxtunes.py login`; deployment-side sign-in instructions are in [DEPLOY.md](DEPLOY.md).

Automated tests cover authentication, persistence/migrations, queue fairness, playback failure handling, guest attribution, favorites, stats, host configuration and playlist sharing. Live account permissions, deployed-device behavior and audible playback still require verification on the installation.

Node runs the browser-script and kiosk checks used by CI:

```sh
node --check web/app.js
node --check web/host.js
node --check web/room.js
node --check web/playlists.js
node --check web/kiosk.js
node --check web/legacy.js
node --test tests/test_kiosk.cjs
```

For an isolated local Docker build, use `docker compose -f compose.yml -f compose.build.yml up -d --build`. Keep the same two files for subsequent operations on that build. Use separate configuration and data when testing against an existing installation.

## Publishing a version

The repository's GitHub Actions workflow runs tests on main/PRs. A version tag publishes both its numbered image and `ghcr.io/natsteff/unicorntunes:latest` for amd64 and arm64 using the repository's scoped `GITHUB_TOKEN`. The first GHCR publication defaults private; verify package visibility/access after publication. Grant server users read access as needed. No personal GHCR write credential is stored in the repository. Tests, private records and runtime data are excluded from the image by an allowlist build context.
