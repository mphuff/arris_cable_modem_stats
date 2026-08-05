"""
    Periodically run an internet speed test and record the results.

    Uses the official Ookla Speedtest CLI (`speedtest --format=json`) to measure
    real WAN download / upload throughput, latency, jitter, and packet loss, then
    writes the results to InfluxDB (the same database the modem stats go to) so they
    show up on the same Grafana dashboard.  A `file` destination is also supported for
    running without InfluxDB.

    Structured to mirror arris_stats.py / godaddy_ddns.py: a config.ini (+ ENV
    overrides) drives a long-lived sleep loop, so it deploys the same way (systemd /
    launchd) as the other services in this repo.

    Why a separate service (not folded into the modem poll loop): a saturating speed
    test moves hundreds of MB and takes ~15-40s, so it must NOT block the modem's fast
    (~60s) sampling loop.  It also runs far less often -- hourly by default -- with a
    random jitter each cycle so samples spread across the clock instead of always
    landing on the same minute.

    NOTE: the Ookla CLI is a separate binary you install on the host (it is NOT a pip
    package); see deploy/speedtest.service and docs/speedtest-service.md.

    https://github.com/andrewfraley/arris_cable_modem_stats
"""
# pylint: disable=line-too-long

import os
import sys
import json
import time
import random
import logging
import argparse
import subprocess
import configparser


def main():
    """ MAIN """

    args = get_args()
    init_logger(args.debug)

    config = get_config(args.config)

    # Re-init the logger if we set speedtest_stats_debug in ENV or config.ini
    if config['speedtest_stats_debug']:
        init_logger(True)

    destination = config['destination']

    first = True
    while True:
        if not first:
            sleep_for = next_sleep_interval(config)
            logging.info('Sleeping for %s seconds', sleep_for)
            sys.stdout.flush()
            time.sleep(sleep_for)
        first = False

        # Run the speed test
        raw = run_speedtest(config)
        if not raw:
            logging.error('Speed test produced no result, giving up until next interval')
            if config['exit_on_error']:
                error_exit('Speed test produced no result.  Exiting since exit_on_error is True', config)
            continue

        stats = parse_speedtest(raw)
        if not stats:
            logging.error('Could not parse speed test result, giving up until next interval')
            if config['exit_on_error']:
                error_exit('Could not parse speed test result.  Exiting since exit_on_error is True', config)
            continue

        logging.info('Speed test: %.2f Mbps down / %.2f Mbps up, ping %.1f ms (server %s)',
                     stats['download_mbps'], stats['upload_mbps'], stats['ping_ms'], stats['server_name'])

        # Where should we send the results?
        if destination == 'influxdb':
            send_to_influx(stats, config)
        elif destination == 'file':
            send_to_file(stats, config)
        else:
            error_exit('Destination %s not supported!  Aborting.' % destination, sleep=False)


def get_args():
    """ Get argparser args """
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', metavar='config_file_path', help='Path to config file', required=True)
    parser.add_argument('--debug', help='Enable debug logging', action='store_true', required=False, default=False)
    args = parser.parse_args()
    return args


def get_config(config_path=None):
    """ Grab config from the ini config file,
        then grab the same variables from ENV to override
    """

    default_config = {
        'speedtest_stats_debug': False,
        'destination': 'influxdb',
        'file_path': 'speedtest_stats.jsonl',

        # Cadence: base interval + a random jitter added/subtracted each cycle so the
        # test does not always fire on the same clock minute (which would bias results
        # and, across restarts, sync every host to the same instant).  3600 +/- 600 =>
        # roughly hourly, landing anywhere in a 20-minute window.
        'sleep_interval': 3600,
        'sleep_jitter': 600,

        # The Ookla Speedtest CLI binary + options.  server_id 'None' lets Ookla pick
        # the best server automatically; pin one (e.g. from `speedtest --servers`) for
        # consistent longitudinal comparison.  timeout guards a hung test.
        'speedtest_cmd': 'speedtest',
        'speedtest_server_id': None,
        'speedtest_timeout': 120,

        'exit_on_error': False,
        'sleep_before_exit': True,

        # Influx -- same keys/DB as the modem service so it lands on the same datasource
        'influx_host': 'localhost',
        'influx_port': 8086,
        'influx_database': 'cable_modem_stats',
        'influx_username': None,
        'influx_password': None,
        'influx_use_ssl': False,
        'influx_verify_ssl': True,
    }

    config = default_config.copy()

    # Get config from config.ini first
    if config_path:

        # Some hacky action to get the config without using section headings in the file
        # https://stackoverflow.com/a/10746467/866057
        parser = configparser.RawConfigParser()
        section = 'MAIN'
        with open(config_path) as f:
            file_content = '[%s]\n' % section + f.read()
        parser.read_string(file_content)

        for param in default_config:
            config[param] = parser[section].get(param, default_config[param])

    # Get it from ENV now and override anything we find
    for param in config:
        if os.environ.get(param):
            config[param] = os.environ.get(param)

    # Special handling depending on type
    for param in config:

        # If the default value is a boolean, but we have a string, convert it
        if isinstance(default_config[param], bool) and isinstance(config[param], str):
            config[param] = str_to_bool(string=config[param], name=param)

        # If the default value is an int, but we have a string, convert it
        if isinstance(default_config[param], int) and isinstance(config[param], str):
            config[param] = int(config[param])

        # Finally any 'None' string should just be None
        if default_config[param] is None and config[param] == 'None':
            config[param] = None

    return config


def next_sleep_interval(config):
    """ base sleep_interval +/- a random jitter (seconds), never below 1s.  Keeps the
        test from firing on the same clock minute every hour.
    """
    base = int(config['sleep_interval'])
    jitter = int(config['sleep_jitter'])
    if jitter <= 0:
        return base
    return max(1, int(base + random.uniform(-jitter, jitter)))


def run_speedtest(config):
    """ Shell out to the Ookla Speedtest CLI and return its raw JSON stdout, or None.

        --accept-license / --accept-gdpr make the first run non-interactive (the CLI
        otherwise blocks on a prompt).  --format=json emits a single result object.
    """
    cmd = [config['speedtest_cmd'], '--format=json', '--accept-license', '--accept-gdpr']
    if config['speedtest_server_id']:
        cmd.append('--server-id=%s' % config['speedtest_server_id'])

    logging.info('Running speed test: %s', ' '.join(cmd))
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                timeout=int(config['speedtest_timeout']), check=False)
    except FileNotFoundError:
        logging.error('Speedtest CLI not found (command: %r).  Install the Ookla Speedtest CLI and/or set '
                      'speedtest_cmd to its full path.  See docs/speedtest-service.md', config['speedtest_cmd'])
        return None
    except subprocess.TimeoutExpired:
        logging.error('Speed test timed out after %ss', config['speedtest_timeout'])
        return None
    except Exception as exception:  # pylint: disable=broad-except
        logging.error('Error running speed test: %s', exception)
        return None

    if result.returncode != 0:
        logging.error('Speed test exited %s: %s', result.returncode, (result.stderr or result.stdout or '').strip())
        return None

    return result.stdout


def parse_speedtest(raw):
    """ Parse the Ookla JSON result into a normalized stats dict.

        Ookla reports download/upload "bandwidth" in BYTES per second; we convert to
        Mbps (bytes * 8 / 1e6).  packetLoss can be absent on some servers -> None.
    """
    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as exception:
        logging.error('Speed test output was not valid JSON: %s', exception)
        return None

    # A well-formed result has type "result"; anything else (e.g. a "log" line) is not
    # a measurement we can use.
    if data.get('type') and data.get('type') != 'result':
        logging.error('Unexpected speed test output type: %r', data.get('type'))
        return None

    download = data.get('download') or {}
    upload = data.get('upload') or {}
    ping = data.get('ping') or {}
    server = data.get('server') or {}
    result = data.get('result') or {}

    if 'bandwidth' not in download or 'bandwidth' not in upload:
        logging.error('Speed test result missing download/upload bandwidth')
        return None

    stats = {
        'timestamp': data.get('timestamp'),
        'download_mbps': round(download['bandwidth'] * 8 / 1_000_000, 2),
        'upload_mbps': round(upload['bandwidth'] * 8 / 1_000_000, 2),
        'ping_ms': _as_float(ping.get('latency')),
        'jitter_ms': _as_float(ping.get('jitter')),
        'packet_loss': _as_float(data.get('packetLoss')),
        'download_bytes': int(download.get('bytes', 0)),
        'upload_bytes': int(upload.get('bytes', 0)),
        'server_id': str(server.get('id', '')),
        'server_name': server.get('name', ''),
        'server_location': server.get('location', ''),
        'isp': data.get('isp', ''),
        'result_url': result.get('url', ''),
    }
    return stats


def _as_float(value):
    """ Coerce to float, or None if missing/uncastable (packet loss can be absent). """
    if value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def build_point(stats):
    """ Build the single InfluxDB point for a speed test result.  Fields that are None
        (e.g. packet_loss on a server that doesn't report it) are dropped, since Influx
        cannot store a null field value.
    """
    fields = {
        'download_mbps': stats['download_mbps'],
        'upload_mbps': stats['upload_mbps'],
        'ping_ms': stats['ping_ms'],
        'jitter_ms': stats['jitter_ms'],
        'packet_loss': stats['packet_loss'],
        'download_bytes': stats['download_bytes'],
        'upload_bytes': stats['upload_bytes'],
        'result_url': stats['result_url'],
    }
    fields = {key: value for key, value in fields.items() if value is not None}

    point = {
        'measurement': 'speedtest',
        'tags': {
            'server_id': stats['server_id'],
            'server_name': stats['server_name'],
            'isp': stats['isp'],
        },
        'fields': fields,
    }
    if stats.get('timestamp'):
        point['time'] = stats['timestamp']
    return point


def send_to_influx(stats, config):
    """ Send the speed test result to InfluxDB (measurement "speedtest"). """
    logging.info('Sending speed test to InfluxDB (%s:%s)', config['influx_host'], config['influx_port'])

    from influxdb import InfluxDBClient
    from influxdb.exceptions import InfluxDBClientError, InfluxDBServerError

    influx_client = InfluxDBClient(
        config['influx_host'],
        config['influx_port'],
        config['influx_username'],
        config['influx_password'],
        config['influx_database'],
        config['influx_use_ssl'],
        config['influx_verify_ssl'],
    )

    series = [build_point(stats)]

    try:
        influx_client.write_points(series)
    except (InfluxDBClientError, ConnectionError, InfluxDBServerError, ConnectionRefusedError) as exception:

        # If DB doesn't exist, try to create it
        if hasattr(exception, 'code') and exception.code == 404:
            logging.warning('Database %s Does Not Exist.  Attempting to create database',
                            config['influx_database'])
            influx_client.create_database(config['influx_database'])
            influx_client.write_points(series)
        else:
            logging.error(exception)
            logging.error('Failed To Write To InfluxDB')
            return

    logging.info('Successfully wrote speed test to InfluxDB')
    logging.debug('Influx series sent to db:')
    logging.debug(series)


def send_to_file(stats, config):
    """ Append the speed test result to a JSON Lines file (no-InfluxDB fallback). """
    path = config['file_path']
    logging.info('Writing speed test to file %s', path)
    with open(path, 'a') as handle:
        handle.write(json.dumps(build_point(stats)) + '\n')


def error_exit(message, config=None, sleep=True):
    """ Log error, sleep if needed, then exit 1 """
    logging.error(message)
    if sleep and config and config['sleep_before_exit']:
        logging.info('Sleeping for %s seconds before exiting since sleep_before_exit is True', config['sleep_interval'])
        time.sleep(int(config['sleep_interval']))
    sys.exit(1)


def str_to_bool(string, name):
    """ Return True if string ~= 'true' """
    if string.lower() == 'true':
        return True
    if string.lower() == 'false':
        return False

    raise ValueError('Config parameter % s should be boolean "true" or "false", but value is neither of those.' % name)


def init_logger(debug=False):
    """ Start the python logger """
    log_format = '%(asctime)s %(levelname)-8s %(message)s'

    if debug:
        level = logging.DEBUG
    else:
        level = logging.INFO

    # https://stackoverflow.com/a/61516733/866057
    try:
        root_logger = logging.getLogger()
        root_logger.setLevel(level)
        root_handler = root_logger.handlers[0]
        root_handler.setFormatter(logging.Formatter(log_format))
    except IndexError:
        logging.basicConfig(level=level, format=log_format)


if __name__ == '__main__':
    main()
