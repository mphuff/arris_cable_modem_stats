"""
    Netgear CM1000 / CM1000v2 support.

    The CM1000 authenticates its status page with plain HTTP Basic Auth (no token
    pre-step), and — unlike the SB8200 — does not render the channel tables as
    static HTML.  Instead the firmware ships the data as pipe-delimited strings
    inside JavaScript (var tagValueList = '...') which the page's own JS unpacks
    into the visible tables.  We pull those strings out directly with a regex.

    parse() returns the same dict shape as the SB8200 module so it feeds straight
    into the shared InfluxDB writer and reuses the existing Grafana dashboard.
"""
# pylint: disable=line-too-long

import re
import logging

from .common import http_get

# The CM1000 uses per-request HTTP Basic Auth, so there is no token login pre-step.
USES_LOGIN_TOKEN = False


def login(config):  # pylint: disable=unused-argument
    """ The CM1000 has no separate login step; Basic Auth is applied per request
        in get_html().  Present only so every modem module exposes the same API.
    """
    return None


def get_html(config, credential):  # pylint: disable=unused-argument
    """ Fetch the DocsisStatus page using HTTP Basic Auth, return raw html (or None). """
    url = config['modem_url']
    verify_ssl = config['modem_verify_ssl']

    auth = None
    if config['modem_auth_required']:
        auth = (config['modem_username'], config['modem_password'])

    logging.info('Retreiving stats from %s', url)
    return http_get(url, verify_ssl, auth=auth)


def parse(html):
    """ Parse the Netgear DocsisStatus JavaScript strings into the modem stats dict. """
    logging.info('Parsing HTML for modem model cm1000')

    stats = {'downstream': [], 'upstream': []}

    # Downstream: a leading token holds the channel count, then 9 fields per channel:
    # channel, lock status, modulation, channel_id, frequency, power, snr, correctables, uncorrectables
    downstream_raw = get_tag_value_list(html, 'InitDsTableTagValue')
    if downstream_raw:
        tokens = downstream_raw.split('|')
        tokens.pop(0)  # leading channel count
        while len(tokens) >= 9:
            channel, tokens = tokens[0:9], tokens[9:]

            channel_id = channel[3].strip()
            # Unlocked / empty channels have a non-numeric channel id, skip them
            if not channel_id.isdigit():
                continue

            stats['downstream'].append({
                'channel_id': channel_id,
                'frequency': clean_number(channel[4]),
                'power': clean_number(channel[5]),
                'snr': clean_number(channel[6]),
                'corrected': clean_number(channel[7]),
                'uncorrectables': clean_number(channel[8]),
            })

    logging.debug('downstream stats: %s', stats['downstream'])
    if not stats['downstream']:
        logging.error('Failed to get any downstream stats! Probably a parsing issue in parse() for cm1000')

    # Upstream: a leading token holds the channel count, then 7 fields per channel:
    # channel, lock status, channel type, channel_id, symbol rate, frequency, power
    upstream_raw = get_tag_value_list(html, 'InitUsTableTagValue')
    if upstream_raw:
        tokens = upstream_raw.split('|')
        tokens.pop(0)  # leading channel count
        while len(tokens) >= 7:
            channel, tokens = tokens[0:7], tokens[7:]

            channel_id = channel[3].strip()
            if not channel_id.isdigit():
                continue

            stats['upstream'].append({
                'channel_id': channel_id,
                'frequency': clean_number(channel[5]),
                'power': clean_number(channel[6]),
            })

    logging.debug('upstream stats: %s', stats['upstream'])
    if not stats['upstream']:
        logging.error('Failed to get any upstream stats! Probably a parsing issue in parse() for cm1000')

    return stats


def get_tag_value_list(html, init_function):
    """ Pull the first `var tagValueList = '...'` string that follows the given
        JavaScript init function (e.g. InitDsTableTagValue) on the status page.
    """
    match = re.search(
        re.escape(init_function) + r"[\s\S]*?var\s+tagValueList\s*=\s*'([^']*)'",
        html,
    )
    if not match:
        logging.error('Could not find tagValueList for %s in Netgear status page', init_function)
        return None
    return match.group(1)


def clean_number(value):
    """ Strip Netgear unit suffixes / whitespace so the value can be cast to int/float
        by the InfluxDB writer.  Order matters: remove 'dBmV' before 'dB' and 'MHz'
        before 'Hz' so the shorter suffix does not clip the longer one.
    """
    for unit in ('dBmV', 'MHz', 'dB', 'Hz'):
        value = value.replace(unit, '')
    return value.strip()
