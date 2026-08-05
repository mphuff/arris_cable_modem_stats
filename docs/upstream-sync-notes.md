# Upstream sync notes (deferred task)

Captured while deciding **not** to merge `upstream/main` into this fork. This is the
reference for a future, scoped sync — not a plan to do a full merge.

Upstream: `andrewfraley/arris_cable_modem_stats` (default branch **`main`**).
This fork: `mphuff/arris_cable_modem_stats` (default branch **`master`**).

## Where we stand

- **Fork point:** `2d882aa` (upstream "Merge pull request #21 … urllib_vuln").
- **Upstream is ~109 commits ahead** of our fork point.
- **We are ~21 commits ahead** with work upstream doesn't have: the per-modem module
  refactor (`src/modems/`), Netgear CM1000/CM1000v2 support + event log, the file
  destination, heartbeat, the Docker/Grafana local stack, the GoDaddy DDNS service, and
  the launchd/systemd deploy files.

To refresh these numbers:
```bash
git remote add upstream https://github.com/andrewfraley/arris_cable_modem_stats
git fetch upstream
git log --oneline origin/master..upstream/main      # what upstream has that we don't
git log --oneline upstream/main..origin/master      # our unique work
```

## Why we are NOT doing a full merge

The two trees refactored `src/arris_stats.py` in **incompatible** directions:

- **We** split it into a generic driver + `src/modems/` modules.
- **Upstream** kept it monolithic and layered in an **InfluxDB 2.x client**
  (`influxdb-client`), a **Splunk destination** (`splunk-hec-handler`), a `log_level`
  setting (replacing our `arris_stats_debug` bool), and `destination = stdout`.

A `git merge upstream/main` would conflict heavily across `arris_stats.py`, `config.ini`,
`Dockerfile`, `requirements.txt`, and the tests, and would drag our working **InfluxDB
1.8** stack toward 2.x for no benefit we're seeking. Not worth the risk to a setup that
works.

## Recommended scoped sync (in priority order)

### 1. Security dependency bumps — do this one

Our pins are old; upstream has current ones. **Apply by editing `src/requirements.txt`
directly** — do *not* `git cherry-pick` the dependabot commits (they target upstream's
diverged `requirements.txt` and will conflict). Bump only the deps we actually use:

| Dep | Ours | Target | Upstream ref |
|---|---|---|---|
| requests | 2.25.1 | **2.32.4** | PR #61 (`acbe5e7`) |
| urllib3 | 1.26.5 | **1.26.19** | PR #59 (`971a219`) |
| certifi | 2021.5.30 | **2024.7.4** | PR #60 (`84270dc`) |
| idna | 2.10 | **3.7** | PR #57 (`440b536`) |

Do **not** pull in upstream's `influxdb-client`, `boto3/botocore`, or
`splunk-hec-handler` additions — we don't use them. After bumping, run
`bash tests/run_tests.sh` and a live smoke test (the pinned deps are only imported
lazily, so tests pass regardless, but a real run exercises `requests`/`influxdb`).

### 2. SB8200 table-header skip fix — evaluate/port

Upstream `50d15e4` ("fix upstream table header skip for sb8200", PR #50) fixes a header
row being parsed as data on some SB8200 firmwares. It's against the **monolithic** file,
so it won't cherry-pick cleanly — check whether our `src/modems/arris_sb8200.py` already
handles this and, if not, port the one-line guard by hand. (Low urgency: we run a CM1000,
not an SB8200.)

### 3. Nice-to-haves — low priority, conflict-heavy

- `destination = stdout` (upstream `594ef91`) for piping to `jq`. We already have a
  `file` destination that covers the no-InfluxDB case; stdout is marginal.
- `log_level` (upstream `0cd249d`) replacing the `*_debug` bool. Cleaner, but it churns
  our config schema and the config-consistency tests across every service. Skip unless we
  adopt it everywhere at once.

### 4. Explicitly skip

- InfluxDB 2.x migration (`afraley/influx2`) — we're committed to InfluxDB 1.8.
- Splunk HEC destination — not used.
- boto3/S3 — the AWS Timestream experiment was retired.

## Suggested execution

Do #1 on its own small `claude/*` branch (one-file change + test run), open a PR, merge.
Treat #2 as a separate investigation. Leave #3/#4 unless the need arises.
