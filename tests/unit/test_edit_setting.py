# -*- coding: utf-8 -*-
"""edit_setting: settings-dialog buttons that edit a text setting via the keyboard.

Kodi's inline settings edit field eats LEFT once per character before focus
leaves it, so text settings are buttons that run this handler instead.
"""
from unittest.mock import patch

import pytest

import tests.conftest  # noqa: F401 — installs Kodi mocks
from lib import ui


@pytest.fixture
def addon():
    a = ui._addon
    saved = dict(a._settings)
    a._settings.clear()
    yield a
    a._settings.clear()
    a._settings.update(saved)


def _run(params, confirmed=True, text=''):
    with patch.object(ui.xbmc, 'Keyboard') as kb_cls:
        kb = kb_cls.return_value
        kb.isConfirmed.return_value = confirmed
        kb.getText.return_value = text
        ui.edit_setting(params)
    return kb_cls, kb


@pytest.mark.parametrize('sid,label', [('wsuser', 30031), ('labelformat', 30059)])
def test_visible_setting_prefills_keyboard_and_saves_confirmed_text(addon, sid, label):
    addon.setSetting(sid, 'old')
    kb_cls, kb = _run({'id': sid}, text='new')
    kb_cls.assert_called_once_with('old', 'String_{0}'.format(label), False)
    kb.doModal.assert_called_once_with()
    assert addon.getSetting(sid) == 'new'


def test_password_keyboard_is_hidden_and_starts_empty(addon):
    """Typing the password afresh: nothing left over to delete."""
    addon.setSetting('wspass', 'secret')
    kb_cls, _ = _run({'id': 'wspass'}, text='fresh')
    kb_cls.assert_called_once_with('', 'String_30032', True)
    assert addon.getSetting('wspass') == 'fresh'


def test_password_button_shows_a_fixed_mask_once_set(addon):
    _run({'id': 'wspass'}, text='secret')
    assert addon.getSetting('wspass_mask') == ui.PASSWORD_MASK
    assert 'secret' not in ui.PASSWORD_MASK and len(ui.PASSWORD_MASK) != len('secret')


def test_cleared_password_clears_the_mask(addon):
    addon.setSetting('wspass', 'secret')
    addon.setSetting('wspass_mask', ui.PASSWORD_MASK)
    _run({'id': 'wspass'}, text='')
    assert (addon.getSetting('wspass'), addon.getSetting('wspass_mask')) == ('', '')


@pytest.mark.parametrize('sid', ['wsuser', 'wspass'])
def test_changed_credentials_drop_the_saved_login_token(addon, sid):
    """The token belongs to the old account; keeping it keeps the old login."""
    addon.setSetting(sid, 'old')
    addon.setSetting('token', 'tok')
    _run({'id': sid}, text='new')
    assert addon.getSetting('token') == ''


@pytest.mark.parametrize('sid,text,confirmed', [
    ('wsuser', 'same', True),       # unchanged value
    ('wsuser', 'new', False),       # cancelled
    ('labelformat', 'new', True),   # not a credential
])
def test_token_kept_when_credentials_do_not_change(addon, sid, text, confirmed):
    addon.setSetting(sid, 'same')
    addon.setSetting('token', 'tok')
    _run({'id': sid}, confirmed=confirmed, text=text)
    assert addon.getSetting('token') == 'tok'


@pytest.mark.parametrize('password,mask,expected', [
    ('secret', '', None),          # saved before the mask existed
    ('', 'stale', ''),             # password gone, mask left behind
    ('secret', None, None),        # already in sync
    ('', '', ''),
])
def test_sync_password_mask_matches_the_saved_password(addon, password, mask, expected):
    expected = ui.PASSWORD_MASK if expected is None else expected
    addon.setSetting('wspass', password)
    addon.setSetting('wspass_mask', ui.PASSWORD_MASK if mask is None else mask)
    ui.sync_password_mask()
    assert addon.getSetting('wspass_mask') == expected


def test_cancel_keeps_the_old_value(addon):
    addon.setSetting('wsuser', 'old')
    _run({'id': 'wsuser'}, confirmed=False, text='')
    assert addon.getSetting('wsuser') == 'old'


def test_confirmed_empty_text_clears_the_value(addon):
    addon.setSetting('labelformat', 'old')
    _run({'id': 'labelformat'}, text='')
    assert addon.getSetting('labelformat') == ''


@pytest.mark.parametrize('params', [{'id': 'token'}, {'id': 'duuid'}, {}])
def test_ids_outside_the_whitelist_are_never_touched(addon, params):
    addon.setSetting('token', 'tok')
    kb_cls, _ = _run(params, text='evil')
    kb_cls.assert_not_called()
    assert addon.getSetting('token') == 'tok'
    assert 'duuid' not in addon._settings
