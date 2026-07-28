"""
    Netgear CM1000 / CM1000v2 support.

    Auth (verified against a CM1000v2): NOT HTTP Basic Auth.  Login is a form POST
    guarded by a per-page-load CSRF-like `webToken`, in three steps:

      1. GET  /GenieLogin.asp        -> sets cookies, embeds the webToken
      2. POST /goform/GenieLogin     -> loginUsername / loginPassword / webToken / login=1
                                        (send the step-1 cookies + a Referer)
      3. GET  /DocsisStatus.asp      -> the real status page, using the session cookie

    The management interface is plain HTTP only (no HTTPS).  Crucially, the modem
    does NOT return 401/302 when unauthenticated -- it returns 200 with a tiny
    JavaScript redirect stub -- so "am I logged in?" must be decided by sniffing the
    response body, not the HTTP status code.

    Parsing: the live channel data is rendered server-side into static HTML tables
    (ids dsTable / usTable / d31dsTable / d31usTable), which is what a non-JS client
    (curl / requests) receives.  NOTE: the page also contains JavaScript
    `InitDsTableTagValue()` / `InitUsTableTagValue()` functions with a
    `var tagValueList = '...'` string -- on this firmware those hold STALE placeholder
    data, not the live values, so we deliberately parse the tables and ignore the JS.

    parse() returns the same dict shape as the SB8200 module so it feeds straight into
    the shared InfluxDB writer and Grafana dashboard.
"""
# pylint: disable=line-too-long

import re
import logging
from urllib.parse import urlparse

import requests

from .common import HEADERS, http_get

# The CM1000 needs the form-login pre-step (which establishes a session cookie)
# before the status page can be fetched.
USES_LOGIN_TOKEN = True

LOGIN_PAGE = 'GenieLogin.asp'
LOGIN_ACTION = 'goform/GenieLogin'
# The CM1000 allows only one admin session. When another is active, the login POST
# returns a "logged in from another device" page whose form posts here; submitting
# "yes" takes over the session.
MULTI_LOGIN_ACTION = 'goform/MultiLogin'
EVENT_LOG_PAGE = 'EventLog.asp'

# The modem's HTTP server is slow and occasionally leaves the connection hanging.
REQUEST_TIMEOUT = 15

# Column index of each stat within a table's data-row <td> cells, per table id.
# Downstream tables carry snr/corrected/uncorrectables; upstream tables do not.
#
#   dsTable    (DOCSIS 3.0 QAM) : Channel|Lock|Modulation|ChannelID|Frequency|Power|SNR|Unerrored|Correctable|Uncorrectable
#   d31dsTable (DOCSIS 3.1 OFDM): Channel|Lock|Mod/Profile|ChannelID|Frequency|Power|SNR|SubcarrierRange|Unerrored|Correctable|Uncorrectable
#   usTable    (DOCSIS 3.0)     : Channel|Lock|Modulation|ChannelID|Frequency|Power
#   d31usTable (DOCSIS 3.1 OFDMA): Channel|Lock|Mod/Profile|ChannelID|Frequency|Power
DOWNSTREAM_TABLES = {
    'dsTable':    {'channel_id': 3, 'frequency': 4, 'power': 5, 'snr': 6, 'corrected': 8, 'uncorrectables': 9},
    'd31dsTable': {'channel_id': 3, 'frequency': 4, 'power': 5, 'snr': 6, 'corrected': 9, 'uncorrectables': 10},
}
UPSTREAM_TABLES = {
    'usTable':    {'channel_id': 3, 'frequency': 4, 'power': 5},
    'd31usTable': {'channel_id': 3, 'frequency': 4, 'power': 5},
}


def base_url(config):
    """ Derive scheme://host from the configured status-page URL so we can build the
        login-page and login-action URLs without needing extra config keys.
    """
    parts = urlparse(config['modem_url'])
    return '%s://%s' % (parts.scheme, parts.netloc)


def login(config):
    """ Run the CM1000 form login and return an authenticated requests.Session (used
        as the "credential" the driver hands back to get_html), or None on failure.
    """
    base = base_url(config)
    login_url = '%s/%s' % (base, LOGIN_PAGE)
    action_url = '%s/%s' % (base, LOGIN_ACTION)
    verify_ssl = config['modem_verify_ssl']

    session = requests.Session()
    session.headers.update(HEADERS)

    logging.info('Obtaining login session from Netgear modem at %s', login_url)

    # 1. GET the login page: this sets the session cookies and embeds the webToken.
    try:
        resp = session.get(login_url, verify=verify_ssl, timeout=REQUEST_TIMEOUT)
    except Exception as exception:  # pylint: disable=broad-except
        logging.error(exception)
        logging.error('Error fetching Netgear login page %s', login_url)
        return None

    if resp.status_code != 200:
        logging.error('Error fetching Netgear login page %s (status %s)', login_url, resp.status_code)
        return None

    token = get_web_token(resp.text)
    if not token:
        logging.error('Could not find webToken on Netgear login page; cannot log in')
        return None
    logging.debug('scraped webToken: %s', token)

    # 2. POST the credentials with the token (Referer helps some firmwares).
    payload = {
        'loginUsername': config['modem_username'],
        'loginPassword': config['modem_password'],
        'webToken': token,
        'login': '1',
    }
    try:
        resp = session.post(action_url, data=payload, headers={'Referer': login_url},
                            verify=verify_ssl, timeout=REQUEST_TIMEOUT)
    except Exception as exception:  # pylint: disable=broad-except
        logging.error(exception)
        logging.error('Error posting Netgear login to %s', action_url)
        return None

    if resp.status_code != 200:
        logging.error('Netgear login POST to %s returned status %s', action_url, resp.status_code)
        return None

    # The CM1000 allows only one admin session.  If another is already active (e.g. a
    # prior scraper session the modem still thinks is alive after an outage, or a
    # browser logged into the modem), the login POST returns a "you are currently
    # logged in from another device" interstitial instead of the status page.  Click
    # "Yes" to take over the session -- this is the fix for both the interstitial and
    # the failure to resume after an internet outage, where the modem was still
    # holding the stale pre-outage session.
    if is_multi_login_page(resp.text):
        logging.info('Netgear reports an existing admin session; taking it over ("Yes")')
        resp = _confirm_multi_login(session, base, resp.text, verify_ssl)
        if resp is None:
            return None

    # The modem returns 200 even on a bad login and simply re-serves the login form,
    # so detect failure by content.  Only return the session once we are certain we
    # are NOT looking at the login form or the multi-login interstitial -- returning a
    # false-positive session here is what made the scraper loop forever on redirect
    # stubs after an outage.
    if is_multi_login_page(resp.text):
        logging.error('Netgear still shows the "logged in from another device" page after taking over; '
                      'giving up this attempt (will retry).')
        return None
    if 'loginUsername' in resp.text or 'GenieLogin' in resp.text:
        logging.error('Netgear login failed (received the login form again). Check username/password, '
                      'or another admin session (a browser logged into the modem) may be active.')
        return None

    return session


def is_multi_login_page(html):
    """ True if the html is the CM1000 "you are currently logged in from another
        device" interstitial, whose form posts to /goform/MultiLogin.
    """
    if not html:
        return False
    lowered = html.lower()
    return 'logged in from another device' in lowered or 'goform/multilogin' in lowered


def _confirm_multi_login(session, base, html, verify_ssl):
    """ Handle the "logged in from another device" interstitial by POSTing "Yes" to
        /goform/MultiLogin (with the page's fresh webToken) to take over the session.
        Returns the response, or None on error.
    """
    action_url = '%s/%s' % (base, MULTI_LOGIN_ACTION)
    token = get_web_token(html)
    if not token:
        logging.error('Could not find webToken on the Netgear multi-login page; cannot take over session')
        return None

    # The interstitial form submits the "yes" button (name=yes, value=yes) along with
    # the webToken.  Act / RetailSessionId are present as empty hidden fields.
    payload = {'yes': 'yes', 'webToken': token, 'Act': '', 'RetailSessionId': ''}
    try:
        resp = session.post(action_url, data=payload, headers={'Referer': '%s/%s' % (base, LOGIN_PAGE)},
                            verify=verify_ssl, timeout=REQUEST_TIMEOUT)
    except Exception as exception:  # pylint: disable=broad-except
        logging.error(exception)
        logging.error('Error posting Netgear multi-login takeover to %s', action_url)
        return None

    if resp.status_code != 200:
        logging.error('Netgear multi-login POST to %s returned status %s', action_url, resp.status_code)
        return None

    return resp


def get_html(config, credential):
    """ Fetch the DocsisStatus page.  `credential` is the authenticated Session from
        login(); returns the raw html, or None (including when the modem hands back an
        unauthenticated redirect stub with a 200 status).
    """
    url = config['modem_url']
    verify_ssl = config['modem_verify_ssl']

    logging.info('Retreiving stats from %s', url)

    # If auth isn't required (unusual for the CM1000) we have no session; best effort.
    if credential is None:
        return _reject_stub(http_get(url, verify_ssl))

    session = credential
    try:
        resp = session.get(url, headers={'Referer': base_url(config) + '/'},
                           verify=verify_ssl, timeout=REQUEST_TIMEOUT)
    except Exception as exception:  # pylint: disable=broad-except
        logging.error(exception)
        logging.error('Error retreiving html from %s', url)
        return None

    if resp.status_code != 200:
        logging.error('Error retreiving html from %s (status %s)', url, resp.status_code)
        return None

    return _reject_stub(resp.text)


def _reject_stub(html):
    """ Return the html only if it is the real status page; None if it is the
        unauthenticated JavaScript redirect stub (which the modem serves with a 200).
    """
    if not html:
        return None
    if 'redirectPage' in html or 'GenieLogin.asp' in html:
        logging.error('Netgear returned an unauthenticated redirect stub; the session may have '
                      'expired or another admin is logged into the modem')
        return None
    return html


def get_web_token(html):
    """ Scrape the webToken from the login page.  Netgear renders it UNQUOTED
        (e.g. `name="webToken" value=1784158156 />`), so the regex must accept both
        quoted and unquoted values, in either attribute order.
    """
    match = re.search(r'name=["\']?webToken["\']?[^>]*value=["\']?(\d+)', html, re.IGNORECASE)
    if match:
        return match.group(1)
    # Some firmwares emit value before name.
    match = re.search(r'value=["\']?(\d+)["\']?[^>]*name=["\']?webToken', html, re.IGNORECASE)
    return match.group(1) if match else None


def parse(html):
    """ Parse the Netgear DocsisStatus page into the modem stats dict. """
    logging.info('Parsing HTML for modem model cm1000')

    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')

    stats = {'downstream': [], 'upstream': []}
    for table_id, field_map in DOWNSTREAM_TABLES.items():
        stats['downstream'].extend(parse_channel_table(soup, table_id, field_map))
    for table_id, field_map in UPSTREAM_TABLES.items():
        stats['upstream'].extend(parse_channel_table(soup, table_id, field_map))

    logging.debug('downstream stats: %s', stats['downstream'])
    if not stats['downstream']:
        logging.error('Failed to get any downstream stats! Probably a parsing issue in parse() for cm1000')
    logging.debug('upstream stats: %s', stats['upstream'])
    if not stats['upstream']:
        logging.error('Failed to get any upstream stats! Probably a parsing issue in parse() for cm1000')

    return stats


def parse_channel_table(soup, table_id, field_map):
    """ Parse one channel table (located by its id) into a list of stat dicts, one per
        locked channel.  Rows for un-provisioned channels are reported by the modem with
        channel_id 0 / "Not Locked" and are skipped.
    """
    table = soup.find('table', id=table_id)
    if not table:
        return []

    max_index = max(field_map.values())
    channels = []
    for row in table.find_all('tr'):
        cells = [cell.get_text(strip=True) for cell in row.find_all('td')]

        # Data rows start with a numeric channel index; skip the header row.
        if not cells or not cells[0].isdigit() or len(cells) <= max_index:
            continue

        channel_id = cells[field_map['channel_id']].strip()
        # Un-provisioned / not-locked channels report channel_id 0; skip them so we
        # don't emit zero-valued points that also collide on the channel_id tag.
        if not channel_id.isdigit() or channel_id == '0':
            continue

        channels.append({key: clean_number(cells[idx]) for key, idx in field_map.items()})

    return channels


def clean_number(value):
    """ Strip Netgear unit suffixes / whitespace so the value can be cast to int/float
        by the InfluxDB writer.  Order matters: remove 'dBmV' before 'dB' and 'MHz'
        before 'Hz' so the shorter suffix does not clip the longer one.
    """
    for unit in ('dBmV', 'MHz', 'dB', 'Hz'):
        value = value.replace(unit, '')
    return value.strip()


# --- Event log ------------------------------------------------------------------
#
# The EventLog.asp page carries its data ONLY inside the JavaScript
# InitTagValue() function, as a pseudo-XML string:
#
#   <docsDevEventTable>
#     <tr><docsDevEvIndex>1</docsDevEvIndex><docsDevEvFirstTime>2026-07-22, 03:32:16</docsDevEvFirstTime>
#         <docsDevEvLastTime>...</docsDevEvLastTime><docsDevEvCounts>1</docsDevEvCounts>
#         <docsDevEvLevel>Notice (6)</docsDevEvLevel><docsDevEvId>74010100</docsDevEvId>
#         <docsDevEvText>CM-STATUS message sent. ...</docsDevEvText></tr>
#     ...
#   </docsDevEventTable>
#
# (The visible <table id="eventlog_table"> only has a header row; the JS injects the
# data rows client-side, so a non-JS client must read the string.)

EVENT_FIELDS = {
    'index': 'docsDevEvIndex',
    'first_time': 'docsDevEvFirstTime',
    'last_time': 'docsDevEvLastTime',
    'counts': 'docsDevEvCounts',
    'level': 'docsDevEvLevel',
    'event_id': 'docsDevEvId',
    'text': 'docsDevEvText',
}


def get_event_log_html(config, credential):
    """ Fetch EventLog.asp using the same authenticated session as the status page. """
    base = base_url(config)
    url = '%s/%s' % (base, EVENT_LOG_PAGE)
    verify_ssl = config['modem_verify_ssl']

    logging.info('Retreiving event log from %s', url)

    if credential is None:
        return _reject_stub(http_get(url, verify_ssl))

    session = credential
    try:
        resp = session.get(url, headers={'Referer': base + '/'},
                           verify=verify_ssl, timeout=REQUEST_TIMEOUT)
    except Exception as exception:  # pylint: disable=broad-except
        logging.error(exception)
        logging.error('Error retreiving event log from %s', url)
        return None

    if resp.status_code != 200:
        logging.error('Error retreiving event log from %s (status %s)', url, resp.status_code)
        return None

    return _reject_stub(resp.text)


def parse_event_log(html):
    """ Parse the Netgear event log into a list of event dicts, newest first:

        {'index', 'first_time', 'last_time', 'counts', 'level', 'level_name',
         'priority', 'event_id', 'text'}

        `level` is the raw string (e.g. "Notice (6)"); `level_name` / `priority` are
        the split-out parts ("Notice", "6").
    """
    logging.info('Parsing Netgear event log')

    match = re.search(r"InitTagValue[\s\S]*?var\s+xmlFormat\s*=\s*'([^']*)'", html)
    if not match:
        logging.error('Could not find the event log xmlFormat string in EventLog.asp')
        return []

    events = []
    for row in re.findall(r'<tr>(.*?)</tr>', match.group(1), re.DOTALL):
        event = {key: _xml_tag(row, tag) for key, tag in EVENT_FIELDS.items()}
        event['level_name'], event['priority'] = _split_level(event['level'])
        events.append(event)

    logging.debug('parsed %s event log entries', len(events))
    if not events:
        logging.error('Event log string found but no entries parsed in parse_event_log()')

    return events


def _xml_tag(row, tag):
    """ Return the text inside <tag>...</tag> within a single event row, or ''. """
    match = re.search('<%s>(.*?)</%s>' % (tag, tag), row, re.DOTALL)
    return match.group(1).strip() if match else ''


def _split_level(level):
    """ "Notice (6)" -> ("Notice", "6"); falls back to (level, '') if it doesn't match. """
    match = re.match(r'(.*?)\s*\((\d+)\)', level)
    if match:
        return match.group(1).strip(), match.group(2)
    return level, ''
