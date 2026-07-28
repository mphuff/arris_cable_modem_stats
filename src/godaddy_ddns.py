"""
    Keep a GoDaddy DNS record in sync with this network's public (WAN) IP.

    The Arris cable modem status page does not expose the public WAN IP, so we
    discover it by querying an external "what's my IP" echo service.  We then
    compare it to the current value of a specific GoDaddy DNS record and, only
    if it has changed, update the record via the GoDaddy Domains API.

    Structured to mirror arris_stats.py (config.ini + ENV overrides, sleep loop).

    https://github.com/andrewfraley/arris_cable_modem_stats
"""
# pylint: disable=line-too-long

import os
import sys
import time
import logging
import argparse
import configparser
import requests

HEADERS = {
    'User-Agent': 'arris_cable_modem_stats-godaddy_ddns',
}


def main():
    """ MAIN """

    args = get_args()
    init_logger(args.debug)

    config = get_config(args.config)

    # Re-init the logger if we set godaddy_ddns_debug in ENV or config.ini
    if config['godaddy_ddns_debug']:
        init_logger(True)

    validate_config(config)

    sleep_interval = int(config['sleep_interval'])

    first = True
    while True:
        if not first:
            logging.info('Sleeping for %s seconds', sleep_interval)
            sys.stdout.flush()
            time.sleep(sleep_interval)
        first = False

        # Find our current public / WAN IP
        public_ip = get_public_ip(config)
        if not public_ip:
            logging.error('Could not determine public IP, giving up until next interval')
            if config['exit_on_error']:
                error_exit('Could not determine public IP.  Exiting since exit_on_error is True', config)
            continue

        # Find what GoDaddy currently has for this record
        current_record_ip = get_godaddy_record(config)
        if current_record_ip is None:
            logging.error('Could not read current GoDaddy record, giving up until next interval')
            if config['exit_on_error']:
                error_exit('Could not read current GoDaddy record.  Exiting since exit_on_error is True', config)
            continue

        fqdn = build_fqdn(config)

        # Only write if it actually changed
        if current_record_ip == public_ip:
            logging.info('%s already points at %s, no update needed', fqdn, public_ip)
            continue

        logging.info('%s is %s but public IP is %s, updating record', fqdn, current_record_ip, public_ip)
        updated = update_godaddy_record(config, public_ip)
        if not updated:
            logging.error('Failed to update GoDaddy record')
            if config['exit_on_error']:
                error_exit('Failed to update GoDaddy record.  Exiting since exit_on_error is True', config)
            continue

        logging.info('Successfully updated %s to %s', fqdn, public_ip)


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
        'godaddy_ddns_debug': False,
        'sleep_interval': 3600,

        # How we discover our public / WAN IP.  Comma separated list of URLs that
        # each return our public IP as plain text.  Tried in order until one works.
        'ip_lookup_urls': 'https://api.ipify.org,https://checkip.amazonaws.com,https://ifconfig.me/ip',
        'ip_lookup_timeout': 10,

        # GoDaddy Domains API
        'godaddy_api_url': 'https://api.godaddy.com',
        # Preferred: a Personal Access Token (PAT) from developer.godaddy.com,
        # sent as an "Authorization: Bearer <token>" header.
        'godaddy_api_token': None,
        # Legacy fallback: an sso-key API key/secret pair.  Only used if
        # godaddy_api_token is not set.
        'godaddy_api_key': None,
        'godaddy_api_secret': None,
        'godaddy_domain': None,          # e.g. example.com
        'godaddy_record_name': '@',      # e.g. home, or @ for the root domain
        'godaddy_record_type': 'A',
        'godaddy_record_ttl': 3600,
        'godaddy_api_timeout': 15,

        'exit_on_error': False,
        'sleep_before_exit': True,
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


def validate_config(config):
    """ Make sure we have the settings we can't run without """
    if not config['godaddy_domain']:
        error_exit('Missing required config parameter: godaddy_domain', config, sleep=False)

    has_token = bool(config['godaddy_api_token'])
    has_keypair = bool(config['godaddy_api_key']) and bool(config['godaddy_api_secret'])
    if not has_token and not has_keypair:
        error_exit('Missing GoDaddy credentials: set godaddy_api_token (a Personal Access Token), '
                   'or both godaddy_api_key and godaddy_api_secret', config, sleep=False)


def build_fqdn(config):
    """ Human readable name of the record we're managing """
    name = config['godaddy_record_name']
    domain = config['godaddy_domain']
    if name in ('@', '', None):
        return domain
    return '%s.%s' % (name, domain)


def get_public_ip(config):
    """ Ask external services what our public (WAN) IP is.
        Returns the first valid IPv4 we get back, else None.
    """
    urls = [url.strip() for url in config['ip_lookup_urls'].split(',') if url.strip()]
    timeout = int(config['ip_lookup_timeout'])

    for url in urls:
        logging.debug('Looking up public IP via %s', url)
        try:
            resp = requests.get(url, headers=HEADERS, timeout=timeout)
            if resp.status_code != 200:
                logging.warning('Got status %s from %s', resp.status_code, url)
                continue
            ip = resp.text.strip()
            resp.close()
        except Exception as exception:  # pylint: disable=broad-except
            logging.warning('Error looking up public IP via %s: %s', url, exception)
            continue

        if is_valid_ipv4(ip):
            logging.debug('Public IP is %s (via %s)', ip, url)
            return ip

        logging.warning('%s returned something that is not an IPv4 address: %r', url, ip)

    return None


def godaddy_headers(config):
    """ Auth + content headers for the GoDaddy API.
        Prefer a Personal Access Token (Bearer) if provided; otherwise fall
        back to a legacy sso-key API key/secret pair.
    """
    headers = dict(HEADERS)
    if config['godaddy_api_token']:
        headers['Authorization'] = 'Bearer %s' % config['godaddy_api_token']
    else:
        headers['Authorization'] = 'sso-key %s:%s' % (config['godaddy_api_key'], config['godaddy_api_secret'])
    headers['Content-Type'] = 'application/json'
    headers['Accept'] = 'application/json'
    return headers


def godaddy_record_url(config):
    """ Build the GoDaddy API url for our specific record """
    return '%s/v1/domains/%s/records/%s/%s' % (
        config['godaddy_api_url'].rstrip('/'),
        config['godaddy_domain'],
        config['godaddy_record_type'],
        config['godaddy_record_name'],
    )


def get_godaddy_record(config):
    """ Get the current value (data) of our GoDaddy record.
        Returns the IP string, '' if the record does not exist yet, or None on error.
    """
    url = godaddy_record_url(config)
    logging.debug('Reading current record from %s', url)

    try:
        resp = requests.get(url, headers=godaddy_headers(config), timeout=int(config['godaddy_api_timeout']))
        if resp.status_code != 200:
            logging.error('Error reading record from GoDaddy (status %s): %s', resp.status_code, resp.text)
            return None
        records = resp.json()
        resp.close()
    except Exception as exception:  # pylint: disable=broad-except
        logging.error('Error reading record from GoDaddy: %s', exception)
        return None

    if not records:
        # Record doesn't exist yet; treat as empty so we'll create it
        return ''

    return records[0].get('data', '')


def update_godaddy_record(config, ip):
    """ Replace our GoDaddy record with the given IP.  Returns True on success. """
    url = godaddy_record_url(config)
    body = [{'data': ip, 'ttl': int(config['godaddy_record_ttl'])}]
    logging.debug('PUT %s %s', url, body)

    try:
        resp = requests.put(url, headers=godaddy_headers(config), json=body, timeout=int(config['godaddy_api_timeout']))
        if resp.status_code not in (200, 204):
            logging.error('Error updating record at GoDaddy (status %s): %s', resp.status_code, resp.text)
            return False
        resp.close()
    except Exception as exception:  # pylint: disable=broad-except
        logging.error('Error updating record at GoDaddy: %s', exception)
        return False

    return True


def is_valid_ipv4(ip):
    """ Basic IPv4 sanity check without pulling in extra deps """
    if not ip:
        return False
    octets = ip.split('.')
    if len(octets) != 4:
        return False
    for octet in octets:
        if not octet.isdigit():
            return False
        if not 0 <= int(octet) <= 255:
            return False
        # Reject leading zeros like 01 so we don't accept junk
        if len(octet) > 1 and octet[0] == '0':
            return False
    return True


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
