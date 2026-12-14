"""CLIProxyAPI management contract selection.

CLIProxyAPI retires the built-in /v0/management API on 2027-01-01 00:00 UTC.
Every v8 route OmaProxy uses already exists in the pinned v8.0.13, so callers
prefer v8 and keep v0 only for older backends such as the v7 releases still
covered by CI. Detection is a single read of a safe scalar; it never reads
credentials or the full configuration document.
"""
import urllib.error

V0 = "/v0/management/"
V8 = "/v8/management/"
PROBE = V8 + "config/config-version"


def is_v8(api):
    """Return True when the backend serves the v8 management contract.

    A missing route (404/405) identifies a v0-only backend. Any other failure,
    such as rejected credentials, propagates so callers keep their own error
    handling instead of silently falling back to a retired API.
    """
    try:
        version = api(PROBE)
        if type(version) is not int or version != 8:
            raise ValueError("Unexpected management API version. Check the backend version and base URL.")
        return True
    except urllib.error.HTTPError as error:
        if error.code not in (404, 405):
            raise
        error.close()
        return False


def etag(headers):
    """Return the config revision token sent by v8.0.31+ backends, if any."""
    return next((value for key, value in (headers or {}).items() if key.lower() == "etag"), "")
