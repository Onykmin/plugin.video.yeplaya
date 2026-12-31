# -*- coding: utf-8 -*-
# Module: metadata
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

from lib.logging import log_debug
from lib.api import getinfo
from lib.utils import todict


def _streams(info, kind):
    """The <stream> entries of info[kind] as a list (todict gives one or many)."""
    section = info.get(kind) or {}
    if 'stream' not in section:
        return []
    streams = section['stream']
    return streams if isinstance(streams, list) else [streams]


def extract_video_info(info):
    """Resolution and codec of the first video stream."""
    result = {}
    streams = _streams(info, 'video')
    if streams:
        video = streams[0]
        width = video.get('width', '')
        height = video.get('height', '')
        if width and height:
            result['resolution'] = '{0}x{1}'.format(width, height)
        if 'format' in video:
            result['video_codec'] = video['format']
    return result


def extract_audio_info(info):
    """One "LANG FORMAT Nch" entry per audio stream."""
    audio_info = []
    for audio in _streams(info, 'audio'):
        parts = []
        if audio.get('language'):
            parts.append(audio['language'].upper())
        if audio.get('format'):
            parts.append(audio['format'])
        if audio.get('channels'):
            parts.append('{0}ch'.format(audio['channels']))
        if parts:
            audio_info.append(' '.join(parts))
    return {'audio': ', '.join(audio_info)} if audio_info else {}


def extract_subtitle_info(info):
    """Languages of the subtitle streams."""
    langs = [sub['language'].upper() for sub in _streams(info, 'subtitle')
             if sub.get('language')]
    return {'subtitles': ', '.join(langs)} if langs else {}


def enrich_file_metadata(file_dict, ident, token):
    """Fetch and enrich file_dict with metadata from API."""
    if not ident or ident == 'unknown':
        return False

    try:
        info_xml = getinfo(ident, token, quiet=True)
        if not info_xml:
            return False

        info = todict(info_xml)
        file_dict['file_info'] = {}

        file_dict['file_info'].update(extract_video_info(info))
        file_dict['file_info'].update(extract_audio_info(info))
        file_dict['file_info'].update(extract_subtitle_info(info))

        return True
    except Exception as e:
        log_debug('Failed to enrich metadata for {0}: {1}'.format(ident, e))
        return False
