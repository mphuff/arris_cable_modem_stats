# Internet speed-test service

A periodic WAN speed test (download / upload / latency / jitter / packet loss) recorded
to InfluxDB and shown on Grafana, alongside the DOCSIS modem stats. It answers the
question the modem stats can't: *am I actually getting the speed I pay for?*

It is a standalone service (`src/speedtest_stats.py`) that deploys exactly like the
other services in this repo (`arris_stats.py`, `godaddy_ddns.py`): a tracked
`*_config.ini` + ENV overrides drive a long-lived sleep loop under systemd or launchd.

## Why a separate service (not part of the modem loop)

- A speed test **saturates the line** — it moves hundreds of MB and takes ~15–40s. If
  it ran inside the modem's ~60s poll loop it would stall DOCSIS sampling every time.
- It runs on a **totally different cadence** — hourly, not every minute.

So it's its own process, its own timer, writing its own measurement into the *same*
InfluxDB database (`cable_modem_stats`) so it lands on the same Grafana datasource.

## Tool: Ookla Speedtest CLI

We use the **official Ookla Speedtest CLI** (`speedtest`), not the older Python
`speedtest-cli` package:

- Accurate at gigabit; measures the real ISP path (what you're paying for).
- First-class `--format=json` output that we parse directly.
- Actively maintained; consistent server network.

> ⚠️ It is a **binary**, installed separately — *not* a `pip` package, and *not* the
> `speedtest-cli` apt/pip tool. Verify you have the right one with `speedtest --version`
> (Ookla's prints "Speedtest by Ookla").

### Install

**Linux (Debian / Ubuntu):**
```bash
curl -s https://packagecloud.io/install/repositories/ookla/speedtest-cli/script.deb.sh | sudo bash
sudo apt install speedtest
speedtest --accept-license --accept-gdpr     # accept once
```

**Linux Mint (and other Ubuntu derivatives):** the packagecloud script keys off the
distro **codename**, and Ookla only publishes for Ubuntu codenames. On Mint it writes a
repo for e.g. `xia` (Mint 22.1) / `wilma` (Mint 22) / `virginia` (Mint 21.3), which
Ookla does not have — so `apt install speedtest` fails with *"Unable to locate package
speedtest"* even though the repo installed fine. Repoint the list at the matching Ubuntu
base, then reinstall:
```bash
# Mint 22.x -> Ubuntu 24.04 "noble";  Mint 21.x -> "jammy"  (check: cat /etc/os-release | grep UBUNTU_CODENAME)
sudo sed -i -e 's#/linuxmint/#/ubuntu/#g' -e 's/ xia / noble /g; s/ wilma / noble /g; s/ virginia / jammy /g' \
  /etc/apt/sources.list.d/ookla_speedtest-cli.list
sudo apt-get update
sudo apt install speedtest
speedtest --accept-license --accept-gdpr
```

**Any Linux, no repo (most robust fallback):** download Ookla's static binary directly.
```bash
# x86_64 (use ...-linux-aarch64.tgz on ARM / a Raspberry Pi)
curl -Lo /tmp/speedtest.tgz https://install.speedtest.net/app/cli/ookla-speedtest-1.2.0-linux-x86_64.tgz
tar -xzf /tmp/speedtest.tgz -C /tmp speedtest
sudo install /tmp/speedtest /usr/local/bin/speedtest
speedtest --accept-license --accept-gdpr
```
`/usr/local/bin` is on PATH, so `speedtest_cmd = speedtest` still works; otherwise point
`speedtest_cmd` at the binary's full path.

**macOS:**
```bash
brew install speedtest --formula             # Ookla's tap
speedtest --accept-license --accept-gdpr
```

The service always passes `--accept-license --accept-gdpr` so unattended runs never
block on the prompt.

## Cadence & jitter

Default is **hourly with ±10 min of jitter** (`sleep_interval = 3600`,
`sleep_jitter = 600`). Each cycle sleeps `3600 ± random(0..600)` seconds.

Why not every minute? Each test consumes real bandwidth and briefly congests the link —
running it constantly would degrade the very connection you're measuring (and everyone
else on the Eero mesh). Hourly gives ~24 clean samples/day. The jitter keeps the test
from always firing on the same clock minute, so samples spread across the hour over time
instead of biasing to one moment (and, across restarts, it de-synchronizes the tests).

The first test runs immediately at startup (a prompt data point), then the jittered loop
takes over.

## Configuration

`src/speedtest_config.ini` (tracked; no secrets — real values can come from ENV or an
EnvironmentFile). ENV overrides the file, same loader as the other services.

| Key | Default | Notes |
|---|---|---|
| `speedtest_stats_debug` | `False` | verbose logging |
| `destination` | `influxdb` | `influxdb` or `file` |
| `file_path` | `speedtest_stats.jsonl` | JSON Lines output for the `file` destination |
| `sleep_interval` | `3600` | base seconds between tests |
| `sleep_jitter` | `600` | ± jitter added each cycle (0 disables) |
| `speedtest_cmd` | `speedtest` | path to the Ookla binary |
| `speedtest_server_id` | `None` | pin a server (see `speedtest --servers`) for consistent comparison; `None` = auto |
| `speedtest_timeout` | `120` | seconds before a hung test is abandoned |
| `exit_on_error` | `False` | if `True`, a failed test exits the process (supervisor restarts it) |
| `sleep_before_exit` | `True` | sleep before a hard exit |
| `influx_*` | localhost:8086 / `cable_modem_stats` | same keys/DB as the modem service |

## Data model (InfluxDB)

Measurement **`speedtest`**, a sibling to `downstream_statistics` /
`upstream_statistics` / `docsis_events`:

```
tags:   server_id, server_name, isp
fields: download_mbps  (float)   # Ookla bandwidth (bytes/s) * 8 / 1e6
        upload_mbps    (float)
        ping_ms        (float)
        jitter_ms      (float)
        packet_loss    (float)   # percent; omitted when the server doesn't report it
        download_bytes (int)
        upload_bytes   (int)
        result_url     (string)  # link to the shareable Ookla result page
```

The point's timestamp is the test's own `timestamp` when present, else the write time.

## Grafana

Two dashboards auto-provision (same folder/datasource as the CM1000 one):

**`internet-reliability.json` → "Internet Reliability"** — the combined, ISP-shareable
board. Speed *measured vs rated* (dashed reference lines at the plan's rated down/up)
sits next to the modem's DOCSIS health, so a slow period can be attributed to the line
vs the ISP at a glance:

- Header note stating the plan + how to read it, then stat tiles (download vs rated,
  upload vs rated, **% of rated download**, ping).
- **Download vs rated** and **Upload vs rated** — each with a dashed line at the rated
  speed; the series goes red below it.
- Modem **downstream power**, **SNR/MER**, and **new uncorrectable codewords** — the
  evidence that the local line is (or isn't) clean.
- **Recent Speed Tests** + **Modem Event Log** tables — the exportable record for an ISP
  ticket.

The rated-speed thresholds/lines are set for a **150 / 35 Mbps** plan; edit the `150` /
`35` values in the panel `thresholds` (and the header text) if your plan differs.

**`speedtest.json` → "Internet Speed Test"** — the speed-only detail board (download vs
upload, ping/jitter, packet loss, recent-tests table). Its stat-tile thresholds are also
tuned to 150 / 35.

## Deploy

Reuse the same venv as the modem scraper (the `influxdb` client is the only dep the
`influxdb` destination needs; `file` needs nothing extra).

**Linux (systemd)** — [`deploy/speedtest-stats.service`](../deploy/speedtest-stats.service),
a long-lived `Type=simple` service (internal loop, no timer needed), matching
`arris-stats.service` / `godaddy-ddns.service`:
```bash
sudo cp deploy/speedtest-stats.service /etc/systemd/system/speedtest-stats.service
sudo sed -i \
  -e "s#/ABSOLUTE/PATH/TO/arris_cable_modem_stats#$PWD#g" \
  -e "s#REPLACE_WITH_USERNAME#$USER#g" \
  /etc/systemd/system/speedtest-stats.service
sudo systemctl daemon-reload
sudo systemctl enable --now speedtest-stats.service
journalctl -u speedtest-stats -f
```

**macOS (launchd)** — [`deploy/com.speedtest-stats.plist`](../deploy/com.speedtest-stats.plist)
(edit the path, then `launchctl bootstrap gui/$(id -u) …`), companion to
`com.arris-stats.plist`.

## Verify

```bash
# One-off, see the JSON the service parses:
speedtest --format=json --accept-license --accept-gdpr | python3 -m json.tool | head

# Run the service once by hand (Ctrl-C after the first result):
python3 src/speedtest_stats.py --config src/speedtest_config.ini --debug

# No InfluxDB? Dump to a file instead:
python3 src/speedtest_stats.py --config src/speedtest_config.ini --debug   # with destination=file
tail -f speedtest_stats.jsonl
```

Expected log line per cycle:
```
Speed test: 942.31 Mbps down / 41.02 Mbps up, ping 12.4 ms (server Chicago)
Successfully wrote speed test to InfluxDB
```

## Troubleshooting

- **`Speedtest CLI not found`** — the binary isn't installed or isn't on PATH; install it
  (above) or set `speedtest_cmd` to its full path (e.g. `/usr/bin/speedtest`).
- **Exit code / license prompt** — run `speedtest --accept-license --accept-gdpr` once
  interactively; the service passes those flags but the first acceptance is per-user.
- **Wrong `speedtest`** — if `speedtest --version` doesn't say "Speedtest by Ookla", you
  have the legacy `speedtest-cli`; remove it or point `speedtest_cmd` at the Ookla binary.
- **Numbers lower than expected** — Wi-Fi and the testing host cap the result; run it on a
  wired host near the modem for a true WAN figure. Pin `speedtest_server_id` so a shifting
  auto-selected server doesn't add noise.
