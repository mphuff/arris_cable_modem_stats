"""
    Pull stats from Arris Cable modem's web interface
    Send stats to InfluxDB

    https://github.com/andrewfraley/arris_cable_modem_stats
"""
# pylint: disable=line-too-long

import os
import sys
import json
import time
import logging
import argparse
import configparser
from datetime import datetime
import urllib3


def main():
    """ MAIN """

    # Imported here (not at module top) so the config-only unit tests can import
    # this module without pulling in the modem packages / their dependencies.
    # Support both run styles: as a script from src/ and as src.arris_stats from the repo root.
    try:
        from modems import get_modem
    except ImportError:
        from src.modems import get_modem

    args = get_args()
    init_logger(args.debug)

    config_path = args.config
    config = get_config(config_path)

    # Re-init the logger if we set arris_stats_debug in ENV or config.ini
    if config['arris_stats_debug']:
        init_logger(True)

    sleep_interval = int(config['sleep_interval'])
    destination = config['destination']
    modem_model = config['modem_model']

    # Disable the SSL warnings if we're not verifying SSL
    if not config['modem_verify_ssl']:
        urllib3.disable_warnings()

    # Each modem lives in its own module under src/modems/ and owns its auth flow
    # and status-page parsing.  The loop below stays generic across all of them.
    modem = get_modem(modem_model)
    if not modem:
        error_exit('Modem model %s not supported!  Aborting' % modem_model, sleep=False)

    credential = None

    first = True
    while True:
        if not first:
            logging.info('Sleeping for %s seconds', sleep_interval)
            sys.stdout.flush()
            time.sleep(sleep_interval)
        first = False

        # Some modems (e.g. SB8200) need a token/cookie login pre-step; others
        # (e.g. CM1000) authenticate per-request inside their own get_html().
        if config['modem_auth_required'] and modem.USES_LOGIN_TOKEN:
            while not credential:
                credential = modem.login(config)
                if not credential and config['exit_on_auth_error']:
                    error_exit('Unable to authenticate with modem.  Exiting since exit_on_auth_error is True', config)
                if not credential:
                    logging.info('Unable to obtain valid login session, sleeping for: %ss', sleep_interval)
                    time.sleep(sleep_interval)

        # Get the HTML from the modem
        html = modem.get_html(config, credential)

        # A login-token modem returning no HTML almost always means its session
        # expired (the CM1000 hands back a redirect stub).  Re-authenticate once in
        # place and retry before treating it as an error, so a routine session timeout
        # neither drops a sample nor (with exit_on_html_error) kills the process.
        if not html and credential and config['modem_auth_required'] and modem.USES_LOGIN_TOKEN:
            logging.info('No HTML with the current session; re-authenticating and retrying')
            credential = modem.login(config)
            if credential:
                html = modem.get_html(config, credential)

        if not html:
            if config['exit_on_html_error']:
                error_exit('No HTML obtained from modem.  Exiting since exit_on_html_error is True', config)
            logging.error('No HTML to parse, giving up until next interval')
            if config['clear_auth_token_on_html_error']:
                logging.info('clear_auth_token_on_html_error is true, clearing credential token')
                credential = None
            continue

        # Parse the HTML to get our stats
        stats = modem.parse(html)

        if not stats or (not stats['upstream'] and not stats['downstream']):
            logging.error(
                'Failed to get any stats, giving up until next interval')
            continue

        # Where should 6we send the results?
        if destination == 'influxdb':
            send_to_influx(stats, config)
        elif destination == 'file':
            send_to_file(stats, config)
        else:
            error_exit('Destination %s not supported!  Aborting.' % destination, sleep=False)

        # Optionally also scrape the modem's event log (only modems that support it
        # expose parse_event_log / get_event_log_html).  Failures here are logged and
        # skipped so they never interrupt the main stats loop.
        if config['poll_event_log'] and hasattr(modem, 'parse_event_log'):
            event_html = modem.get_event_log_html(config, credential)
            events = modem.parse_event_log(event_html) if event_html else []
            if events and destination == 'influxdb':
                send_events_to_influx(events, config)
            elif events and destination == 'file':
                send_events_to_file(events, config)

        # This poll cycle completed successfully; let the heartbeat monitor know.
        send_heartbeat(config)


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

        # Main
        'arris_stats_debug': False,
        'destination': 'influxdb',
        'file_path': 'modem_stats.jsonl',
        'sleep_interval': 300,
        'modem_url': 'https://192.168.100.1/cmconnectionstatus.html',
        'modem_verify_ssl': False,
        'modem_auth_required': False,
        'modem_username': 'admin',
        'modem_password': None,
        'modem_model': 'sb8200',
        'poll_event_log': False,
        'exit_on_auth_error': True,
        'exit_on_html_error': True,
        'clear_auth_token_on_html_error': True,
        'sleep_before_exit': True,
        'heartbeat_url': None,

        # Influx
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

    # Special handling depending ontype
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


def build_stats_points(stats):
    """ Build InfluxDB-style points for one poll's downstream/upstream stats.
        Shared by the InfluxDB writer and the file writer.
    """
    current_time = datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')
    series = []

    for stats_down in stats['downstream']:
        series.append({
            'measurement': 'downstream_statistics',
            'time': current_time,
            'fields': {
                'frequency': int(stats_down['frequency']),
                'power': float(stats_down['power']),
                'snr': float(stats_down['snr']),
                'corrected': int(stats_down['corrected']),
                'uncorrectables': int(stats_down['uncorrectables'])
            },
            'tags': {
                'channel_id': int(stats_down['channel_id'])
            }
        })

    for stats_up in stats['upstream']:
        series.append({
            'measurement': 'upstream_statistics',
            'time': current_time,
            'fields': {
                'frequency': int(stats_up['frequency']),
                'power': float(stats_up['power']),
            },
            'tags': {
                'channel_id': int(stats_up['channel_id'])
            }
        })

    return series


def build_event_points(events):
    """ Build InfluxDB-style points for modem event-log entries.
        Shared by the InfluxDB writer and the file writer.
    """
    series = []
    for event in events:
        try:
            event_time = datetime.strptime(event['first_time'], '%Y-%m-%d, %H:%M:%S')
            timestamp = event_time.strftime('%Y-%m-%dT%H:%M:%SZ')
        except (ValueError, KeyError):
            # Fall back to write-time if the modem's timestamp can't be parsed.
            timestamp = datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')

        series.append({
            'measurement': 'docsis_events',
            'time': timestamp,
            'fields': {
                'count': int(event['counts']) if event.get('counts', '').isdigit() else 1,
                'description': event.get('text', ''),
            },
            'tags': {
                'level': event.get('level_name') or 'Unknown',
                'priority': event.get('priority') or '',
                'event_id': event.get('event_id') or '',
            }
        })
    return series


def send_to_file(stats, config):
    """ Append this poll's stats to config['file_path'] as JSON Lines (no InfluxDB
        needed) -- a simple fallback for running without a time-series database.
    """
    write_points_to_file(build_stats_points(stats), config)


def send_events_to_file(events, config):
    """ Append modem event-log entries to config['file_path'] as JSON Lines. """
    write_points_to_file(build_event_points(events), config)


def write_points_to_file(points, config):
    """ Append InfluxDB-style points to the configured file, one JSON object per line. """
    path = config['file_path']
    try:
        with open(path, 'a') as output:
            for point in points:
                output.write(json.dumps(point) + '\n')
    except OSError as exception:
        logging.error(exception)
        logging.error('Failed to write to file %s', path)
        return

    logging.info('Wrote %s points to %s', len(points), path)


def send_heartbeat(config):
    """ Ping an external heartbeat / dead-man's-switch URL (e.g. Healthchecks.io) after a
        successful poll.  If the scraper dies or hangs, the pings stop and that service
        alerts you.  Any failure here is logged and ignored so an unreachable heartbeat
        URL never disrupts the scrape loop.
    """
    url = config['heartbeat_url']
    if not url:
        return

    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            response.read()
        logging.debug('Heartbeat sent to %s', url)
    except Exception as exception:  # pylint: disable=broad-except
        logging.warning('Heartbeat ping to %s failed: %s', url, exception)


def send_to_influx(stats, config):
    """ Send the stats to InfluxDB """
    logging.info('Sending stats to InfluxDB (%s:%s)', config['influx_host'], config['influx_port'])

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

    series = build_stats_points(stats)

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

    logging.info('Successfully wrote data to InfluxDB')
    logging.debug('Influx series sent to db:')
    logging.debug(series)


def send_events_to_influx(events, config):
    """ Write modem event-log entries to the 'docsis_events' measurement.

        Each event is timestamped with its own first-seen time so re-polling the same
        entry overwrites the same point (the modem keeps a rolling log), rather than
        piling up duplicates.  NOTE: the modem reports times in its own local clock;
        if that isn't UTC the events will be offset from the stats points.
    """
    logging.info('Sending %s event log entries to InfluxDB (%s:%s)', len(events),
                 config['influx_host'], config['influx_port'])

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

    series = build_event_points(events)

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
            logging.error('Failed To Write Event Log To InfluxDB')
            return

    logging.info('Successfully wrote event log to InfluxDB')


def error_exit(message, config=None, sleep=True):
    """ Log error, sleep if needed, then exit 1 """
    logging.error(message)
    if sleep and config and config['sleep_before_exit']:
        logging.info('Sleeping for %s seconds before exiting since sleep_before_exit is True', config['sleep_interval'])
        time.sleep(config['sleep_interval'])
    sys.exit(1)


def write_html(html):
    """ write html to file """
    with open("/tmp/html", "wb") as text_file:
        text_file.write(html)


def read_html():
    """ read html from file """
    with open("/tmp/html", "rb") as text_file:
        html = text_file.read()
    return html


def str_to_bool(string, name):
    """ Return True is string ~= 'true' """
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
