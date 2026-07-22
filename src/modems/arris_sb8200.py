"""
    Arris SB8200 support.

    The SB8200 (on Comcast firmware) requires a token/cookie login: you POST the
    base64-encoded user:pass and get back a "credential" hash that must be sent as
    a cookie on subsequent requests.  The status page is then a set of static HTML
    tables parsed with BeautifulSoup.
"""
# pylint: disable=line-too-long

import base64
import logging
import requests

from .common import HEADERS, http_get

# The SB8200 needs the token login pre-step in the main loop before fetching stats.
USES_LOGIN_TOKEN = True


def login(config):
    """ Get the cookie credential by sending the username and password pair for
        basic auth.  The modem also wants the pair as a base64 encoded GET param.
        Returns the credential hash (used as a cookie), or None on failure.
    """
    logging.info('Obtaining login session from modem')

    url = config['modem_url']
    username = config['modem_username']
    password = config['modem_password']
    verify_ssl = config['modem_verify_ssl']

    # We have to send a request with the username and password encoded as a url
    # param.  Look at the Javascript from the login page for more info on this.
    token = username + ":" + password
    auth_hash = base64.b64encode(token.encode('ascii'))
    auth_url = url + '?' + auth_hash.decode()
    logging.debug('auth_url: %s', auth_url)

    # This responds with our "credential", a hash we send as a cookie on later requests
    try:
        resp = requests.get(auth_url, headers=HEADERS, auth=(username, password), verify=verify_ssl)

        if resp.status_code != 200:
            logging.error('Error authenticating with %s', url)
            logging.error('Status code: %s', resp.status_code)
            logging.error('Reason: %s', resp.reason)
            return None

        credential = resp.text
        resp.close()
    except Exception as exception:  # pylint: disable=broad-except
        logging.error(exception)
        logging.error('Error authenticating with %s', url)
        return None

    if 'Password:' in credential:
        logging.error('Authentication error, received login page.  Check username / password.  SB8200 has some kind of bug that can cause this after too many authentications, the only known fix is to reboot the modem.')
        return None

    return credential


def get_html(config, credential):
    """ Get the status page from the modem, return the raw html (or None). """
    url = config['modem_url']
    verify_ssl = config['modem_verify_ssl']

    cookies = {'credential': credential} if config['modem_auth_required'] else None

    logging.info('Retreiving stats from %s', url)
    status_html = http_get(url, verify_ssl, cookies=cookies)
    if not status_html:
        return None

    if 'Password:' in status_html:
        logging.error('Authentication error, received login page.  Check username / password.  SB8200 has some kind of bug that can cause this after too many authentications, the only known fix is to reboot the modem.')
        if not config['modem_auth_required']:
            logging.warning('You have modem_auth_required to False, but a login page was detected!')
        return None

    return status_html


def parse(html):
    """ Parse the HTML into the modem stats dict. """
    logging.info('Parsing HTML for modem model sb8200')

    # As of Aug 2019 the SB8200 has a bug in its HTML: the tables have an extra
    # </tr> in the table headers, we have to remove it so Beautiful Soup can parse it.
    # Before: <tr><th colspan=7><strong>Upstream Bonded Channels</strong></th></tr>
    # After:  <tr><th colspan=7><strong>Upstream Bonded Channels</strong></th>
    html = html.replace('Bonded Channels</strong></th></tr>', 'Bonded Channels</strong></th>', 2)

    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')
    stats = {}

    # downstream table
    stats['downstream'] = []
    for table_row in soup.find_all("table")[1].find_all("tr"):
        if table_row.th:
            continue

        channel_id = table_row.find_all('td')[0].text.strip()

        # Some firmwares have a header row not already skiped by "if table_row.th", skip it if channel_id isn't an integer
        if not channel_id.isdigit():
            continue

        frequency = table_row.find_all('td')[3].text.replace(" Hz", "").strip()
        power = table_row.find_all('td')[4].text.replace(" dBmV", "").strip()
        snr = table_row.find_all('td')[5].text.replace(" dB", "").strip()
        corrected = table_row.find_all('td')[6].text.strip()
        uncorrectables = table_row.find_all('td')[7].text.strip()

        stats['downstream'].append({
            'channel_id': channel_id,
            'frequency': frequency,
            'power': power,
            'snr': snr,
            'corrected': corrected,
            'uncorrectables': uncorrectables
        })

    logging.debug('downstream stats: %s', stats['downstream'])
    if not stats['downstream']:
        logging.error('Failed to get any downstream stats! Probably a parsing issue in parse() for sb8200')

    # upstream table
    stats['upstream'] = []
    for table_row in soup.find_all("table")[2].find_all("tr"):
        if table_row.th:
            continue

        # Some firmwares have a header row not already skiped by "if table_row.th", skip it if channel_id isn't an integer
        if not channel_id.isdigit():
            continue

        channel_id = table_row.find_all('td')[1].text.strip()
        frequency = table_row.find_all('td')[4].text.replace(" Hz", "").strip()
        power = table_row.find_all('td')[6].text.replace(" dBmV", "").strip()

        stats['upstream'].append({
            'channel_id': channel_id,
            'frequency': frequency,
            'power': power,
        })

    logging.debug('upstream stats: %s', stats['upstream'])
    if not stats['upstream']:
        logging.error('Failed to get any upstream stats! Probably a parsing issue in parse() for sb8200')

    return stats
