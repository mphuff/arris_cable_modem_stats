"""
    Shared plumbing used by every modem module.

    Anything modem-specific (auth flow, HTML/JS parsing) belongs in that modem's
    own module; only genuinely shared HTTP helpers live here.
"""
# pylint: disable=line-too-long

import logging
import requests

HEADERS = {
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.5',
    'Cache-Control': 'max-age=',
    'Connection': 'keep-alive',
    'DNT': '1',
    'Upgrade-Insecure-Requests': '1',
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:82.0) Gecko/20100101 Firefox/82.0',
}


def http_get(url, verify_ssl, cookies=None, auth=None):
    """ Shared GET with the browser-ish headers and consistent error logging.
        Returns the decoded response text, or None on any error / non-200.
    """
    try:
        resp = requests.get(url, headers=HEADERS, cookies=cookies, auth=auth, verify=verify_ssl)
        if resp.status_code != 200:
            logging.error('Error retreiving html from %s', url)
            logging.error('Status code: %s', resp.status_code)
            logging.error('Reason: %s', resp.reason)
            return None
        text = resp.content.decode('utf-8')
        resp.close()
    except Exception as exception:  # pylint: disable=broad-except
        logging.error(exception)
        logging.error('Error retreiving html from %s', url)
        return None

    return text
