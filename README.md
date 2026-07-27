# arris_cable_modem_stats

This is a Python script to scrape stats from the Arris cable modem web interface.  Results are meant to be sent to InfluxDB for use with Grafana, but other targets could be added.  This currently only works with the Arris SB8200.  Credit goes to https://github.com/billimek/SB6183-stats-for-influxdb


## Authentication
In late Oct 2020, Comcast deployed firmware updates to the SB8200 which now require authenticating against the modem.  If your modem requires authentication (you get a login page when browsing to https://192.168.100.1/), then you must edit your config.ini file (or set the matching ENV variables) and set ```modem_auth_required``` to ```True```, and set ```modem_password``` appropriately.  By default, your modem's password is the last eight characters of the serial number, located on a sticker on the bottom of the modem.

There is some kind of bug (at least with Comcast's firmware) where the modem cannot handle more than ~10 sessions.  Once those sessions have been used up, it seems you must wait for them to expire or reboot the modem.  I have not been able to successfully log out of the sessions, but this script attempts to keep reusing the same session as long as it can.

## Run Locally

- Install Python 3.8.x or later
- Clone repo and
    - ```$ cd arris_cable_modem_stats/src```

- Install virtualenv
    - ```$ python3 -m pip install virtualenv```
- Create and activate virtualenv
    - ```$ python3 -m venv venv```
    - ```$ source venv/bin/activate```
- Install pip dependencies
    - ```python3 -m pip install -r requirements.txt```
- Edit config.ini and change influx_host to your influxdb server
- If your cable modem requires authentication, edit config.ini and set:
    - ```modem_auth_required = True```
    - ```modem_password = last_8_chars_of_modem_serial```
- Run arris_stats.py
    - ```python3 arris_stats.py --config config.ini```

## Docker
Run in a Docker container with:

    docker build -t arris_stats .
    docker run arris_stats

Note that the same parameters from config.ini can be set as ENV variables, ENV overrides config.ini.

## Config Settings
Config settings can be provided by the config.ini file, or set as ENV variables.  ENV variables override config.ini.

- arris_stats_debug = False
    - enables debug logs
- destination = influxdb
    - influxdb is the only valid option at this time
- sleep_interval = 300
- modem_url = https://192.168.100.1/cmconnectionstatus.html
- modem_verify_ssl = False
- modem_auth_required = False
- modem_username = admin
- modem_password = None
- modem_model = sb8200
    - only sb8200 is supported at this time
- exit_on_auth_error = True
    - Any auth error will cause an exit, useful when running in a Docker container to get a new session
- exit_on_html_error = True
    - Any error retrieving the html will cause an exit, mostly redundant with exit_on_auth_error
- clear_auth_token_on_html_error = True
    - This is useful if you don't want to exit, but do want to get a new session if/when getting the stats fails
- sleep_before_exit = True
    - If you want to sleep before exiting on errors, useful for Docker container when you have restart = always
- influx_host = localhost
- influx_port = 8086
- influx_database = cable_modem_stats
    - This will be created automatically if it can
- influx_username = None
- influx_password = None
- influx_use_ssl = False
- influx_verify_ssl = True


### Debugging

You can enable debug logs in three ways:

1. Use --debug when running from cli
    - ```pipenv run python3 sb8200_stats.py --debug --config config.ini```
2. Set ENV variable ```arris_stats_debug = true```
3. Set config.ini ```arris_stats_debug = true```

## InfluxDB
The database will be created automatically if the user has permissions (config.ini defaults to anonymous access).  You can set the database name in config.ini using the [INFLUXDB] database parameter.

## Grafana

There are two Grafana examples.  The first only relies on the Python script from this repo, while the second relies on [Telegraf](https://www.influxdata.com/time-series-platform/telegraf/).

### SB8200 Dashboard

- Setup arrris_stats.py to run from somewhere (There's a Docker example below)
- Import a new dashboard using the [grafana/sb8200_grafana.json](grafana/sb8200_grafana.json) file.  Originally exported from Grafana v6.3.3

![SB8200 Dashboard 1](readme/ss1.png)
![SB8200 Dashboard 2](readme/ss2.png)

### Internet Uptime Dashboard

- Install [Telegraf](https://www.influxdata.com/time-series-platform/telegraf/) on your InfluxDB system (or on a separate server/container)
- Drop [influxdb/telegraph_internet_uptime.conf](influxdb/telegraph_internet_uptime.conf) into ```/etc/telegraf/telegraf.d/```  (customize IPs/hosts to your liking)
- Restart/reload Telegraf
- Import [grafana/internet_uptime.json](grafana/internet_uptime.json) into Grafana

![Internet Uptime](readme/internet_uptime.png)

## GoDaddy Dynamic DNS (keep a DNS record pointed at your home IP)

The Arris SB8200 is a bridge modem and its status page does not expose your public WAN IP, so it can't be scraped for this.  Instead, `src/godaddy_ddns.py` discovers your public IP by querying an external "what's my IP" echo service, then keeps a specific GoDaddy DNS record in sync with it.  It's a standalone companion to `arris_stats.py` and follows the same config.ini / ENV pattern, so you can run it on the same box (e.g. once an hour) to keep a reliable DNS name pointed at your home network.

It only writes to GoDaddy when your IP has actually changed (it reads the current record value first and compares), so it's safe to run frequently.

### GoDaddy credentials

GoDaddy exposes a Domains API.  There are two ways to authenticate, and the script supports both:

1. **Personal Access Token (PAT) — recommended.**  Create one at [developer.godaddy.com/en/personal-access-token](https://developer.godaddy.com/en/personal-access-token).  A PAT is a single scoped token that can be given an expiry and revoked independently.  Put it in `godaddy_api_token`; the script sends it as an `Authorization: Bearer <token>` header.  Make sure the token has DNS read + write scope.
2. **Legacy sso-key key/secret.**  Older accounts may have a key + secret pair (from the classic keys page).  Set `godaddy_api_key` and `godaddy_api_secret` instead and the script sends an `Authorization: sso-key <key>:<secret>` header.  This is only used if `godaddy_api_token` is not set, and GoDaddy has this method slated for deprecation, so prefer a PAT.

(GoDaddy formerly required 10+ domains or a Discount Domain Club membership to use this API; that threshold has since been lowered so a single-domain account works.)

### Run Locally

Uses the same virtualenv / dependencies as `arris_stats.py` (only `requests` is needed).

- Edit `src/godaddy_ddns_config.ini` and set at least:
    - `godaddy_api_token` (your Personal Access Token) — or, if using legacy auth, both `godaddy_api_key` and `godaddy_api_secret`
    - `godaddy_domain` (e.g. `example.com`)
    - `godaddy_record_name` (e.g. `home`, or `@` for the root domain)
- Run it:
    - ```python3 godaddy_ddns.py --config godaddy_ddns_config.ini```

### Docker

    docker build -t godaddy_ddns -f Dockerfile.godaddy_ddns .
    docker run -e godaddy_api_token=... -e godaddy_domain=example.com -e godaddy_record_name=home godaddy_ddns

As with `arris_stats.py`, any config.ini setting can be provided as an ENV variable, and ENV overrides config.ini.

### GoDaddy DDNS Config Settings

- godaddy_ddns_debug = False
    - enables debug logs
- sleep_interval = 3600
    - how often to check, in seconds (default is once per hour)
- ip_lookup_urls = https://api.ipify.org,https://checkip.amazonaws.com,https://ifconfig.me/ip
    - comma separated list of services that return your public IP as plain text, tried in order until one works
- ip_lookup_timeout = 10
- godaddy_api_url = https://api.godaddy.com
- godaddy_api_token = None
    - a GoDaddy Personal Access Token (recommended); sent as an `Authorization: Bearer` header
- godaddy_api_key = None
    - legacy sso-key API key (only used if godaddy_api_token is not set)
- godaddy_api_secret = None
    - legacy sso-key API secret (only used if godaddy_api_token is not set)
- godaddy_domain = None
    - the domain to update, e.g. example.com
- godaddy_record_name = @
    - the record/host to update, e.g. home, or @ for the root domain
- godaddy_record_type = A
- godaddy_record_ttl = 3600
- godaddy_api_timeout = 15
- exit_on_error = False
    - if True, any error will cause an exit (useful when running in a Docker container with restart = always to retry)
- sleep_before_exit = True
    - if you want to sleep before exiting on errors, useful for Docker containers
