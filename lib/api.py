# -*- coding: utf-8 -*-
# Module: api
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

import sys
import errno
import hashlib
import string
import uuid
import xbmc
import xbmcaddon
import xbmcgui
import requests
from xml.etree import ElementTree as ET
from md5crypt import md5crypt

# ============================================================================
# Configuration & Constants
# ============================================================================

BASE = 'https://webshare.cz'
API = BASE + '/api/'
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
HEADERS = {'User-Agent': UA, 'Referer': BASE}
REALM = ':Webshare:'

# Global state
_url = sys.argv[0] if len(sys.argv) > 0 else ''
_addon = xbmcaddon.Addon()
_session = requests.Session()
_session.headers = HEADERS.copy()  # Use assignment to avoid header accumulation


# Why the last API call failed: (string id, detail), None after a success.
_last_error = None
# Last error toast shown, so one outage hitting several calls toasts once.
_last_notified = None


# ============================================================================
# Error reporting
# ============================================================================

def _set_error(string_id, detail=''):
    global _last_error
    _last_error = (string_id, detail)


def api_failed():
    """True if the last API call failed."""
    return _last_error is not None


def _error_text(string_id, detail=''):
    text = _addon.getLocalizedString(string_id)
    return '{} ({})'.format(text, detail) if detail else text


def _request_error(e):
    """(string id, detail) for a requests exception."""
    if isinstance(e, requests.exceptions.Timeout):
        return 30109, ''
    if isinstance(e, requests.exceptions.HTTPError):
        # `is not None`: a Response with an error status is falsy.
        return 30110, e.response.status_code if e.response is not None else ''
    if isinstance(e, requests.exceptions.ConnectionError):
        return 30305, ''
    return 30107, ''


def transfer_error_text(e, started=False):
    """Reason a file transfer failed. `started`: data was already flowing."""
    # RequestException is an OSError too, so it must be checked first.
    if isinstance(e, requests.exceptions.RequestException):
        return _error_text(30114) if started else _error_text(*_request_error(e))
    if e.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC)):
        return _error_text(30115)
    if e.errno in (errno.EACCES, errno.EPERM, errno.EROFS, errno.EIO):
        return _error_text(30116)
    return _error_text(30304)


def notify_api_error(rejected=30112, sound=False):
    """Toast why the last API call failed.

    `rejected` is the message used when Webshare answered but refused.
    """
    global _last_notified
    from lib.utils import popinfo

    string_id, detail = _last_error or (30107, '')
    text = _error_text(rejected if string_id == 30112 else string_id, detail)
    if text == _last_notified:
        return
    _last_notified = text
    popinfo(text, icon=xbmcgui.NOTIFICATION_ERROR, time=5000, sound=sound)


def notify_bad_link():
    """Toast that the plugin URL has missing or invalid parameters."""
    from lib.utils import popinfo
    popinfo(_addon.getLocalizedString(30113), icon=xbmcgui.NOTIFICATION_WARNING)


# ============================================================================
# API Functions
# ============================================================================

def api(fnct, data, timeout=30):
    """Make API call to Webshare. None on failure, see notify_api_error."""
    global _last_error
    _last_error = None
    try:
        response = _session.post(API + fnct + "/", data=data, timeout=timeout)
        response.raise_for_status()
        return response
    except requests.exceptions.RequestException as e:
        _set_error(*_request_error(e))
        xbmc.log("yeplaya: API error for " + fnct + ": " + str(e), xbmc.LOGERROR)
        return None


def validate_ident(ident):
    """Validate file identifier format."""
    if not ident:
        return False
    if not isinstance(ident, str):
        return False
    # Prevent injection attacks - only allow alphanumeric and common safe chars
    allowed = string.ascii_letters + string.digits + '_-'
    if not all(c in allowed for c in ident):
        xbmc.log("yeplaya: Invalid ident format: " + str(ident), xbmc.LOGWARNING)
        return False
    # Reasonable length check
    if len(ident) > 100:
        xbmc.log("yeplaya: Ident too long: " + str(len(ident)), xbmc.LOGWARNING)
        return False
    return True


def parse_xml(content):
    """Safely parse XML content with error handling."""
    try:
        # Limit XML size to prevent billion laughs attack
        if len(content) > 10 * 1024 * 1024:  # 10 MB limit
            xbmc.log("yeplaya: XML response too large: " + str(len(content)), xbmc.LOGERROR)
            _set_error(30111)
            return None
        return ET.fromstring(content)
    except ET.ParseError as e:
        xbmc.log("yeplaya: XML parsing error: " + str(e), xbmc.LOGERROR)
        _set_error(30111)
        return None
    except (TypeError, ValueError) as e:
        xbmc.log("yeplaya: Unexpected error parsing XML: " + str(e), xbmc.LOGERROR)
        _set_error(30111)
        return None


def is_ok(xml):
    """Check if XML response has OK status, recording Webshare's error if not."""
    global _last_notified
    if xml is None:
        return False
    if xml.findtext('status') == 'OK':
        _last_notified = None
        return True
    code = (xml.findtext('code') or '').strip()
    xbmc.log("yeplaya: Webshare rejected the request: {} {}".format(
        code, xml.findtext('message') or ''), xbmc.LOGWARNING)
    _set_error(30112, code)
    return False


def login():
    """Login to Webshare and return token, or None after telling the user why."""
    from lib.utils import popinfo

    username = _addon.getSetting('wsuser')
    password = _addon.getSetting('wspass')
    if username == '' or password == '':
        popinfo(_addon.getLocalizedString(30101), sound=True)
        _addon.openSettings()
        return
    response = api('salt', {'username_or_email': username})
    xml = parse_xml(response.content) if response is not None else None
    if xml is None:
        notify_api_error(sound=True)
        return
    if is_ok(xml):
        salt = xml.find('salt').text
        crypted = md5crypt(password.encode('utf-8'), salt.encode('utf-8'))
        encrypted_pass = hashlib.sha1(crypted.encode('utf-8')).hexdigest()
        pass_digest = hashlib.md5((username + REALM + encrypted_pass).encode('utf-8')).hexdigest()
        response = api('login', {'username_or_email': username, 'password': encrypted_pass, 'digest': pass_digest, 'keep_logged_in': 1})
        xml = parse_xml(response.content) if response is not None else None
        if xml is None:
            notify_api_error(sound=True)
            return
        if is_ok(xml):
            token = xml.find('token').text
            _addon.setSetting('token', token)
            return token
    notify_api_error(rejected=30102, sound=True)
    _addon.openSettings()


def revalidate():
    """Return a working token, logging in if needed.

    None means failure and the user was already told why: callers stay silent.
    """
    from lib.utils import popinfo

    for _ in range(3):
        token = _addon.getSetting('token') or login()
        if not token:
            return None
        response = api('user_data', {'wst': token})
        xml = parse_xml(response.content) if response is not None else None
        if xml is None:  # no usable answer: says nothing about the token
            notify_api_error()
            return None
        if is_ok(xml):
            if xml.find('vip').text != '1':
                popinfo(_addon.getLocalizedString(30103), icon=xbmcgui.NOTIFICATION_WARNING)
            return token
        # Token rejected: forget it and log in again.
        _addon.setSetting('token', '')
    notify_api_error()
    return None


def getinfo(ident, wst, quiet=False):
    """Get file info from API, or None after telling the user why.

    `quiet` skips the toast, for lookups that only add optional detail.
    """
    if not validate_ident(ident):
        xbmc.log("yeplaya: Invalid ident in getinfo", xbmc.LOGERROR)
        if not quiet:
            notify_bad_link()
        return None
    # A removed file is only described when asked for explicitly.
    for extra in ({}, {'maybe_removed': 'true'}):
        response = api('file_info', dict({'ident': ident, 'wst': wst}, **extra))
        if response is None:
            break
        xml = parse_xml(response.content)
        if is_ok(xml):
            return xml
    if not quiet:
        notify_api_error(rejected=30307)
    return None


def getlink(ident, wst, dtype='video_stream'):
    """Get download/stream link from API, or None after telling the user why."""
    if not validate_ident(ident):
        xbmc.log("yeplaya: Invalid ident in getlink", xbmc.LOGERROR)
        notify_bad_link()
        return None
    # Webshare wants a stable per-device id.
    duuid = _addon.getSetting('duuid')
    if not duuid:
        duuid = str(uuid.uuid4())
        _addon.setSetting('duuid', duuid)
    data = {'ident': ident, 'wst': wst, 'download_type': dtype, 'device_uuid': duuid}
    response = api('file_link', data)
    if response is not None:
        xml = parse_xml(response.content)
        if is_ok(xml):
            return xml.find('link').text
    notify_api_error(rejected=30308)
    return None


def get_session():
    """Get global session object."""
    return _session


def get_addon():
    """Get global addon object."""
    return _addon


def refresh_addon():
    """Refresh global addon object after settings change."""
    global _addon
    _addon = xbmcaddon.Addon()


def get_url_base():
    """Get URL base for plugin."""
    return _url
