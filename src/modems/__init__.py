"""
    Modem registry.

    Each supported modem is a module exposing the same small interface:

        USES_LOGIN_TOKEN : bool  -- does the main loop need a token login pre-step?
        login(config)            -- return a credential/cookie value, or None
        get_html(config, cred)   -- fetch the status page, return raw html or None
        parse(html)              -- return {'downstream': [...], 'upstream': [...]}

    To add a modem: create a module here and register it in _REGISTRY below.
"""

from . import arris_sb8200
from . import netgear_cm1000

_REGISTRY = {
    'sb8200': arris_sb8200,
    'cm1000': netgear_cm1000,
}

SUPPORTED = sorted(_REGISTRY)


def get_modem(model):
    """ Return the modem module for the given model name, or None if unsupported. """
    return _REGISTRY.get(model)
