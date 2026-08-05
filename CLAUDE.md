# CLAUDE.md

Guidance for Claude Code (and other agents) working in this repository.

## What this project is

A small Python service that scrapes DOCSIS channel statistics from a cable
modem's local web interface and writes them to InfluxDB, where they are
visualized with Grafana. It runs as a long-lived loop (poll → parse → write →
sleep), typically inside a Docker container.

Supported modems (selected via the `modem_model` setting):

- `sb8200` — Arris SB8200
- `cm1000` — Netgear CM1000 / CM1000v2

## Layout

- `src/arris_stats.py` — the generic driver: entry point, config loading, the
  poll→parse→write loop, and the InfluxDB writer (`send_to_influx`). It contains
  **no** modem-specific logic; it selects a modem via the registry and delegates.
- `src/modems/` — one module per supported modem, each owning that modem's auth
  and status-page parsing:
  - `__init__.py` — the registry (`get_modem(model)`, `SUPPORTED`).
  - `common.py` — shared HTTP plumbing (`HEADERS`, `http_get`).
  - `arris_sb8200.py` — Arris SB8200 (token-cookie login, BeautifulSoup tables).
  - `netgear_cm1000.py` — Netgear CM1000/CM1000v2 (`webToken` form login →
    session cookie, BeautifulSoup tables located by id).
- `src/config.ini` — default config file (one `key = value` per line, no INI
  section headers — the loader injects a synthetic `[MAIN]` section).
- `src/requirements.txt` — pinned dependencies.
- `Dockerfile` — builds the container; hard-codes every config key as an `ENV`
  default. Runs `python3 arris_stats.py` from `WORKDIR /src`.
- `tests/test_arris_stats.py` — unittest suite (no pytest).
- `tests/run_tests.sh` — runs every `tests/test_*.py` via `python3 -m tests.<name>`.
- `grafana/` — importable dashboards. `sb8200_grafana.json` works for any
  supported modem since they share the InfluxDB schema.
- `influxdb/` — Telegraf config for the separate internet-uptime dashboard.

### Companion standalone services

Two other services live beside the modem scraper. They are **independent** of the
modem/`src/modems/` machinery but deliberately mirror its shape: each has its own
`get_config()`/`default_config`, its own tracked `*_config.ini` (no secrets — real
values via ENV / an EnvironmentFile), its own long-lived sleep loop, its own
`tests/test_*.py`, and its own `deploy/` unit (systemd + launchd). Add new ones the
same way, and don't couple them to the modem code.

- `src/godaddy_ddns.py` + `src/godaddy_ddns_config.ini` — keeps a GoDaddy DNS record
  pointed at the home WAN IP.
- `src/speedtest_stats.py` + `src/speedtest_config.ini` — periodically runs the Ookla
  Speedtest CLI (subprocess → JSON) and writes a `speedtest` measurement to the same
  InfluxDB DB (`cable_modem_stats`) as the modem stats, so it shares the datasource and
  Grafana. Hourly with `sleep_jitter`. Its config-consistency test lives in
  `tests/test_speedtest_stats.py` (checks `speedtest_config.ini` keys == `default_config`
  keys); it is NOT part of the modem's `config.ini.example`/`Dockerfile` invariant.
  Full spec: `docs/speedtest-service.md`. See also `docs/upstream-sync-notes.md` for the
  deferred fork-sync plan.

## Modem module interface

Every module in `src/modems/` exposes the same small API, which the driver relies
on (see `src/modems/__init__.py`):

- `USES_LOGIN_TOKEN: bool` — whether the driver runs a login pre-step before
  fetching. Both current modems set this `True`, but the credential differs:
  SB8200 returns a cookie hash, CM1000 returns an authenticated `requests.Session`.
- `login(config)` — return a credential (cookie hash, session, or token), or `None`.
- `get_html(config, credential)` — fetch the status page, return raw html or `None`.
- `parse(html)` — return the parser-contract dict below.

Optionally, a modem may also expose `get_event_log_html(config, credential)` +
`parse_event_log(html)` (the CM1000 does) to support the `poll_event_log` feature;
the driver only calls them when both `poll_event_log` is set and the module defines
`parse_event_log`.

## Runtime flow (`main()` in `src/arris_stats.py`)

1. `get_config()` — merges defaults ← `config.ini` ← environment variables (ENV
   wins), coercing types from the default's type (bool/int, and the string
   `'None'` → `None`).
2. `get_modem(modem_model)` selects the modem module (imported lazily inside
   `main()` so the config-only tests don't need the modem deps; the import has a
   `modems` / `src.modems` fallback to work both as a script and as a package).
3. Loop forever:
   - If `modem_auth_required` and `modem.USES_LOGIN_TOKEN`, call `modem.login()`
     until it returns a credential.
   - `modem.get_html()` fetches the status page.
   - `modem.parse()` returns the stats.
   - `send_to_influx()` writes `downstream_statistics` and `upstream_statistics`
     points.
   - If `poll_event_log` is set and the modem module exposes `parse_event_log` /
     `get_event_log_html` (optional interface; only `cm1000` does), also scrape the
     event log and write `docsis_events` points via `send_events_to_influx()`.
   - Sleep `sleep_interval` seconds.

### Parser contract

Every modem's `parse(html)` must return:

```python
{
  'downstream': [
    {'channel_id', 'frequency', 'power', 'snr', 'corrected', 'uncorrectables'},
    ...
  ],
  'upstream': [
    {'channel_id', 'frequency', 'power'},
    ...
  ],
}
```

Values are strings with units stripped (e.g. `'477000000'`, not
`'477000000 Hz'`); `send_to_influx()` casts them (`int`/`float`). Keeping this
shape identical across models is what lets all models reuse `send_to_influx()`
and the same Grafana dashboard.

Both modems' status pages are static HTML tables parsed with BeautifulSoup. The
CM1000 locates its tables by id (`dsTable` / `usTable` / `d31dsTable` /
`d31usTable`, covering DOCSIS 3.0 + 3.1) — note its page *also* contains
JavaScript `tagValueList` strings, but on that firmware those hold **stale**
placeholder data and are deliberately ignored.

## Config consistency — important

`get_config()`'s `default_config` dict is the single source of truth. The real
`src/config.ini` (and `.env`) are git-ignored and kept local with secrets; the repo
tracks templates instead (`src/config.ini.example`, `.env.example`). When you add or
change a setting, update all of:

1. `default_config` in `src/arris_stats.py`
2. `src/config.ini.example` (add the **key**; its value is a filled-in template and
   may differ from the code default)
3. the `ENV` block in `Dockerfile` (key **and** value must match `default_config`)
4. the `default_config` copy in `tests/test_arris_stats.py` (used by `test_get_config`)

`test_config_file` checks that `config.ini.example` has exactly the same **keys** as
`default_config` (values may differ — it's a template); `test_dockerfile` checks the
Dockerfile `ENV` block matches `default_config` **key and value**. Either fails on
drift. The Docker image copies `config.ini.example` → `config.ini` at build so
`--config config.ini` works (ENV still overrides at runtime). Prefer reusing the
existing generic keys (`modem_url`, `modem_auth_required`, `modem_username`,
`modem_password`, `modem_model`, …) over adding new ones, so a new modem needs no
config-schema change.

## Adding a new modem model

1. Create `src/modems/<vendor>_<model>.py` exposing the modem module interface
   above (`USES_LOGIN_TOKEN`, `login`, `get_html`, `parse`). Reuse `common.http_get`
   for the actual request; keep `parse()` returning the parser contract.
2. Register it in `src/modems/__init__.py`'s `_REGISTRY`.
3. Add a unit test with a small captured sample of that modem's status page.
4. Document it in `README.md`. Only touch `config.ini` / `Dockerfile` /
   `default_config` if the model genuinely needs a new setting (prefer reusing the
   generic keys so no config-schema change — and no test churn — is needed).

## Commands

```bash
# Set up a virtualenv and install deps
python3 -m venv venv && . venv/bin/activate
python3 -m pip install -r src/requirements.txt

# Run (from repo root so tests' package imports resolve, or from src/ to run the app)
python3 src/arris_stats.py --config src/config.ini [--debug]

# Tests (run from the repo root)
bash tests/run_tests.sh

# Docker
docker build -t arris_stats .
docker run arris_stats   # override any config key with -e key=value
```

## Conventions / gotchas

- Optional heavy imports (`bs4`, `influxdb`) are imported lazily *inside* the
  functions that use them, so unrelated code and tests run without them.
- The pinned deps in `requirements.txt` are old; some (e.g. `msgpack`) may fail
  to build wheels on very new Python. Tests still pass because those modules are
  only imported lazily. Target Python 3.8 (matches CI and the Dockerfile).
- `--debug` (or `arris_stats_debug = true`) enables verbose logging, including
  the raw parsed channel lists — the first thing to reach for when a parser
  returns nothing.
- Errors during the loop generally log and continue to the next interval; the
  `exit_on_*` settings turn specific failures into a hard exit (useful under a
  Docker `restart: always` policy to force a fresh session).
```
