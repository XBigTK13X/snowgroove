import html
import json
import queue
import threading
import time
import urllib.parse

import soco

from db import db
from log import log
from settings import config

_active_subscriptions = {}
_subscriptions_lock = threading.Lock()
_soco_cache = {}
_soco_cache_lock = threading.Lock()
_status_cache = {}
_status_cache_lock = threading.Lock()


def _log_debug(message):
    if config.debug_remote_players:
        log.player(f'[Sonos-DEBUG] {message}')


def _get_soco_player(device_ip):
    with _soco_cache_lock:
        player = _soco_cache.get(device_ip)
        if player is None:
            player = soco.SoCo(device_ip)
            _soco_cache[device_ip] = player
        return player


def _parse_seconds(time_str):
    if not time_str or not isinstance(time_str, str):
        return 0
    parts = time_str.split(':')
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        elif len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
    except ValueError:
        return 0
    return 0


class SonosTrackCompletionListener:
    def __init__(self, sonos_player, on_finished_callback, remote_player_id=None):
        self.sonos_player = sonos_player
        self.on_finished_callback = on_finished_callback
        self.remote_player_id = remote_player_id
        self._was_playing = False
        self.subscription = None
        self._stop_event = threading.Event()
        self._monitor_thread = None
        self._initial_track_uri = None
        self._last_pos_sec = 0
        self._last_poll_time = 0.0
        _log_debug(
            f'SonosTrackCompletionListener provisioned for speaker UID: {sonos_player.uid}'
        )

    def start(self, subscription):
        self.subscription = subscription
        self._stop_event.clear()

        try:
            current_info = self.sonos_player.get_current_track_info()
            self._initial_track_uri = current_info.get('uri')

            transport_info = self.sonos_player.get_current_transport_info()
            if transport_info.get('current_transport_state') == 'PLAYING':
                self._was_playing = True
        except Exception:
            self._initial_track_uri = None

        self._monitor_thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self._monitor_thread.start()

    def _check_completion(self):
        try:
            track_info = self.sonos_player.get_current_track_info()
            transport_info = self.sonos_player.get_current_transport_info()
            state = transport_info.get('current_transport_state')

            pos_sec = _parse_seconds(track_info.get('position'))
            dur_sec = _parse_seconds(track_info.get('duration'))
            current_uri = track_info.get('uri')

            if state == 'PLAYING':
                self._was_playing = True

            has_advanced = (
                self._initial_track_uri
                and current_uri
                and current_uri != self._initial_track_uri
            )

            pos_wrapped_around = (
                self._was_playing
                and dur_sec > 0
                and self._last_pos_sec >= (dur_sec - 3)
                and pos_sec <= 2
            )
            has_finished = (
                self._was_playing
                and dur_sec > 0
                and pos_sec >= (dur_sec - 1)
                and state != 'PLAYING'
            )

            self._last_pos_sec = pos_sec

            if self.remote_player_id is not None:
                if state == 'PLAYING':
                    player_state = 'playing'
                elif state in ('PAUSED_PLAYBACK', 'PAUSED'):
                    player_state = 'paused'
                elif state in ('TRANSITIONING',):
                    player_state = 'buffering'
                elif has_finished or pos_wrapped_around:
                    player_state = 'complete'
                else:
                    player_state = 'stopped'

                with _status_cache_lock:
                    existing = _status_cache.get(self.remote_player_id, {})
                    _status_cache[self.remote_player_id] = {
                        'timestamp': time.time(),
                        'status': {
                            'position_seconds': pos_sec,
                            'is_playing': state == 'PLAYING',
                            'volume': existing.get('status', {}).get('volume', 0.0),
                            'player_state': player_state,
                        },
                    }

            if has_advanced or has_finished or pos_wrapped_around:
                _log_debug(
                    f'Sonos end-of-track verified (Advanced: {has_advanced}, Finished: {has_finished}, Wrapped: {pos_wrapped_around}). Triggering next hook.'
                )
                self._was_playing = False
                self._stop_event.set()
                threading.Thread(target=self._trigger_completion, daemon=True).start()
                return True
        except Exception as check_err:
            _log_debug(f'Error during completion check: {check_err}')
            if self.remote_player_id is not None:
                db.op.update_remote_player_status(
                    remote_player_id=self.remote_player_id,
                    is_online=False,
                    last_seen=time.time(),
                )
        return False

    def _monitor_loop(self):
        _log_debug(f'Sonos monitor thread started for {self.sonos_player.uid}')
        while not self._stop_event.is_set() and self.subscription:
            try:
                event = self.subscription.events.get(timeout=1.0)
                transport_state = event.variables.get('current_transport_state')
                _log_debug(
                    f'Inbound UPnP AVTransport event received -> State: {transport_state}. Was playing flag: {self._was_playing}'
                )
                if transport_state == 'PLAYING':
                    self._was_playing = True

                if self._check_completion():
                    break
                self._last_poll_time = time.time()
            except queue.Empty:
                now = time.time()
                if self._was_playing and (now - self._last_poll_time) >= 2.0:
                    self._last_poll_time = now
                    if self._check_completion():
                        break
            except Exception as loop_err:
                _log_debug(f'Exception inside Sonos monitor loop: {loop_err}')
                if self.remote_player_id is not None:
                    db.op.update_remote_player_status(
                        remote_player_id=self.remote_player_id,
                        is_online=False,
                        last_seen=time.time(),
                    )
                break

    def _trigger_completion(self):
        self.unsubscribe()
        self.on_finished_callback()

    def unsubscribe(self):
        self._stop_event.set()
        _log_debug(
            f'Tearing down active UPnP subscription for Sonos client: {self.sonos_player.uid}'
        )
        if self.subscription:
            try:
                self.subscription.unsubscribe()
            except Exception as unsub_err:
                _log_debug(f'Gracefully ignored unsubscription exception: {unsub_err}')
            self.subscription = None
        if (
            self._monitor_thread
            and self._monitor_thread.is_alive()
            and self._monitor_thread != threading.current_thread()
        ):
            self._monitor_thread.join(timeout=1.0)
        with _subscriptions_lock:
            if _active_subscriptions.get(self.sonos_player.uid) is self:
                _active_subscriptions.pop(self.sonos_player.uid, None)


def scan_remote_players():
    zone_players = soco.discover(timeout=5)

    remote_players = []

    if not zone_players:
        return remote_players

    for player in zone_players:
        speaker_info = player.get_speaker_info()

        model_name = speaker_info.get('model_name', 'Sonos Player')
        friendly_name = player.player_name

        network_payload = {
            'host': player.ip_address,
            'uid': player.uid,
            'is_visible': player.is_visible,
        }

        remote_player = {
            'kind': 'sonos',
            'device_make': model_name,
            'name': friendly_name,
            'connection_info_json': json.dumps(network_payload),
        }
        remote_players.append(remote_player)

    return remote_players


def act(remote_player, remote_action, music_session):
    connection_info = json.loads(remote_player.connection_info_json)
    sonos_player = _get_soco_player(connection_info['host'])

    try:
        if remote_action == 'pause':
            uid = connection_info.get('uid')
            with _subscriptions_lock:
                existing = _active_subscriptions.get(uid)
            if existing:
                existing.unsubscribe()
            sonos_player.pause()
        elif remote_action == 'stop':
            uid = connection_info.get('uid')
            with _subscriptions_lock:
                existing = _active_subscriptions.get(uid)
            if existing:
                existing.unsubscribe()
            sonos_player.stop()
        elif remote_action.startswith('seek--'):
            seek_target = remote_action.split('seek--')[-1]
            if seek_target.isdigit():
                seek_seconds = int(seek_target)
                formatted_time = time.strftime('%H:%M:%S', time.gmtime(seek_seconds))
                sonos_player.seek(formatted_time)
        elif remote_action.startswith('volume--'):
            volume_target = remote_action.split('volume--')[-1]
            volume_level = float(volume_target)
            if 0.0 <= volume_level <= 1.0:
                sonos_player.volume = volume_level * 100
        with _status_cache_lock:
            _status_cache.pop(remote_player.id, None)
    except Exception as action_error:
        log.player(f'Sonos action failed for {remote_player.name}: {action_error}')
        db.op.update_remote_player_status(
            remote_player_id=remote_player.id,
            is_online=False,
            last_seen=time.time(),
        )


def attach_listener(
    device_ip, on_track_finished, device_uid=None, remote_player_id=None
):
    if not on_track_finished:
        return

    sonos_player = _get_soco_player(device_ip)
    uid = device_uid or sonos_player.uid

    with _subscriptions_lock:
        existing = _active_subscriptions.get(uid)
    if existing:
        existing.unsubscribe()

    try:
        _log_debug(f'Re-attaching UPnP event listener for restored speaker {uid}...')
        listener = SonosTrackCompletionListener(
            sonos_player, on_track_finished, remote_player_id=remote_player_id
        )
        sub = sonos_player.avTransport.subscribe()
        listener.start(sub)
        with _subscriptions_lock:
            _active_subscriptions[uid] = listener
    except Exception as err:
        log.player(f'Failed to re-attach Sonos completion listener: {err}')
        if remote_player_id is not None:
            db.op.update_remote_player_status(
                remote_player_id=remote_player_id,
                is_online=False,
                last_seen=time.time(),
            )


def play(
    device_ip,
    audio_file,
    on_track_finished=None,
    device_uid=None,
    remote_player_id=None,
):
    _log_debug(f'Play invocation initiated. Sonos target IP: {device_ip}')
    audio_url = audio_file['web_path']

    def encode_url(url):
        if not url:
            return url
        parsed_url = urllib.parse.urlparse(url)
        full_path = parsed_url.path
        if parsed_url.fragment:
            full_path = f'{full_path}#{parsed_url.fragment}'
        quoted_path = urllib.parse.quote(full_path, safe='/')
        return urllib.parse.urlunparse(
            (
                parsed_url.scheme,
                parsed_url.netloc,
                quoted_path,
                parsed_url.params,
                parsed_url.query,
                '',
            )
        )

    encoded_audio_url = encode_url(audio_url)
    cover_art_url = (
        encode_url(audio_file['thumbnail_web_path'])
        if audio_file.get('thumbnail_web_path')
        else ''
    )

    title = html.escape(audio_file.get('title', 'Unknown Title'))
    artist = html.escape(audio_file.get('artist', 'Unknown Artist'))
    album = html.escape(audio_file.get('album', 'Unknown Album'))
    escaped_audio_url = html.escape(encoded_audio_url)
    escaped_cover_art_url = html.escape(cover_art_url) if cover_art_url else ''

    sonos_player = _get_soco_player(device_ip)

    uid = device_uid or sonos_player.uid
    _log_debug(f'Resolved player unique identification hash: {uid}')

    with _subscriptions_lock:
        existing = _active_subscriptions.get(uid)
    if existing:
        _log_debug(
            'Stale active UPnP subscription mapping discovered for this unit. Purging old connection.'
        )
        existing.unsubscribe()

    try:
        try:
            sonos_player.mute = False
            if sonos_player.renderingControl:
                sonos_player.renderingControl.SetMute(
                    [('InstanceID', 0), ('Channel', 'Master'), ('DesiredMute', False)]
                )
            if sonos_player.group and sonos_player.group.coordinator:
                sonos_player.group.coordinator.mute = False
        except Exception as mute_err:
            _log_debug(f'Failed to enforce unmuted state: {mute_err}')

        current_track = sonos_player.get_current_track_info()
        transport_info = sonos_player.get_current_transport_info()
        _log_debug(
            f'Current internal state -> URI: {current_track.get("uri")}, State: {transport_info.get("current_transport_state")}'
        )

        if (
            current_track.get('uri') == encoded_audio_url
            and transport_info.get('current_transport_state') == 'PAUSED_PLAYBACK'
        ):
            _log_debug(
                'Matching active URL paused on speaker. Executing raw UPnP resume play command.'
            )
            if on_track_finished:
                _log_debug(
                    'Attaching event tracking hooks to AVTransport handler channel during resume sequence.'
                )
                listener = SonosTrackCompletionListener(
                    sonos_player, on_track_finished, remote_player_id=remote_player_id
                )
                sub = sonos_player.avTransport.subscribe()
                listener.start(sub)
                with _subscriptions_lock:
                    _active_subscriptions[uid] = listener
            sonos_player.play()
            if remote_player_id is not None:
                with _status_cache_lock:
                    _status_cache.pop(remote_player_id, None)
            return

        meta_xml = (
            '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/"'
            ' xmlns:dc="http://purl.org/dc/elements/1.1/"'
            ' xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            '<item id="-1" parentID="-1" restricted="true">'
            f'<dc:title>{title}</dc:title>'
            f'<dc:creator>{artist}</dc:creator>'
            f'<upnp:artist>{artist}</upnp:artist>'
            f'<upnp:album>{album}</upnp:album>'
            + (
                f'<upnp:albumArtURI>{escaped_cover_art_url}</upnp:albumArtURI>'
                if escaped_cover_art_url
                else ''
            )
            + '<upnp:class>object.item.audioItem.musicTrack</upnp:class>'
            f'<res protocolInfo="http-get:*:audio/mpeg:*">{escaped_audio_url}</res>'
            '</item>'
            '</DIDL-Lite>'
        )

        _log_debug('Wiping hardware coordinator playback queue buffer...')
        sonos_player.clear_queue()

        _log_debug(
            f'Injecting track resource configuration URL to internal queue layout. Metadata size: {len(meta_xml)} bytes.'
        )
        sonos_player.add_uri_to_queue(encoded_audio_url, meta=meta_xml)

        if on_track_finished:
            _log_debug(
                'Subscribing listener mapping handler directly to UPnP network broadcast channel...'
            )
            listener = SonosTrackCompletionListener(
                sonos_player, on_track_finished, remote_player_id=remote_player_id
            )
            sub = sonos_player.avTransport.subscribe()
            listener.start(sub)
            with _subscriptions_lock:
                _active_subscriptions[uid] = listener

        _log_debug(
            'Firing play command tracking request for queue position point index 0.'
        )
        sonos_player.play_from_queue(0)
        if remote_player_id is not None:
            with _status_cache_lock:
                _status_cache.pop(remote_player_id, None)
        _log_debug('Sonos network packet transaction pipeline completed successfully.')
    except Exception as sonos_err:
        log.player(
            f'Sonos hardware interaction failed with network execution error: {sonos_err}'
        )
        if remote_player_id is not None:
            db.op.update_remote_player_status(
                remote_player_id=remote_player_id,
                is_online=False,
                last_seen=time.time(),
            )


def get_status(remote_player):
    now = time.time()
    with _status_cache_lock:
        cached_entry = _status_cache.get(remote_player.id)
        if cached_entry and (now - cached_entry['timestamp']) < 1.5:
            return cached_entry['status']

    connection_info = json.loads(remote_player.connection_info_json)
    sonos_player = _get_soco_player(connection_info['host'])

    try:
        track_info = sonos_player.get_current_track_info()
        transport_info = sonos_player.get_current_transport_info()

        position_seconds = _parse_seconds(track_info.get('position', '0:00:00'))

        current_state = transport_info.get('current_transport_state', 'STOPPED')
        is_playing = current_state == 'PLAYING'

        raw_volume = sonos_player.volume
        normalized_volume = max(0.0, min(1.0, round(float(raw_volume) / 100.0, 4)))

        if current_state == 'PLAYING':
            player_state = 'playing'
        elif current_state in ('PAUSED_PLAYBACK', 'PAUSED'):
            player_state = 'paused'
        elif current_state in ('TRANSITIONING',):
            player_state = 'buffering'
        elif current_state == 'STOPPED':
            dur_sec = _parse_seconds(track_info.get('duration', '0:00:00'))
            if dur_sec > 0 and position_seconds >= (dur_sec - 2):
                player_state = 'complete'
            else:
                player_state = 'stopped'
        else:
            player_state = 'stopped'

        status_result = {
            'position_seconds': position_seconds,
            'is_playing': is_playing,
            'volume': normalized_volume,
            'player_state': player_state,
        }

        with _status_cache_lock:
            _status_cache[remote_player.id] = {
                'timestamp': time.time(),
                'status': status_result,
            }

        db.op.update_remote_player_status(
            remote_player_id=remote_player.id,
            is_online=True,
            is_playing=is_playing,
            volume=normalized_volume,
            player_state=player_state,
            last_seen=time.time(),
        )

        return status_result
    except soco.exceptions.SoCoUPnPException as upnp_error:
        if (
            upnp_error.error_code == '711'
            or getattr(upnp_error, 'error_code', None) == 711
        ):
            return {
                'position_seconds': 0,
                'is_playing': False,
                'volume': 0.0,
                'player_state': 'stopped',
            }

        log.player(f'UPnP error from Sonos device {remote_player.name}: {upnp_error}')
        db.op.update_remote_player_status(
            remote_player_id=remote_player.id,
            is_online=False,
            last_seen=time.time(),
        )
        return {
            'position_seconds': 0,
            'is_playing': False,
            'volume': 0.0,
            'player_state': 'stopped',
        }
    except Exception as error_message:
        error_str = str(error_message)
        if '711' in error_str or 'Illegal seek target' in error_str:
            return {
                'position_seconds': 0,
                'is_playing': False,
                'volume': 0.0,
                'player_state': 'stopped',
            }

        log.player(
            f'Failed to fetch status from Sonos device {remote_player.name}: {error_message}'
        )
        db.op.update_remote_player_status(
            remote_player_id=remote_player.id,
            is_online=False,
            last_seen=time.time(),
        )
        return {
            'position_seconds': 0,
            'is_playing': False,
            'volume': 0.0,
            'player_state': 'stopped',
        }
