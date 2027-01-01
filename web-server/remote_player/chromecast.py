import json
import socket
import threading
import time
import urllib.parse
import uuid

import pychromecast
from pychromecast.discovery import HostServiceInfo
from pychromecast.models import CastInfo
from pychromecast.socket_client import (
    CONNECTION_STATUS_CONNECTED,
    CONNECTION_STATUS_CONNECTING,
    CONNECTION_STATUS_DISCONNECTED,
    CONNECTION_STATUS_FAILED,
    CONNECTION_STATUS_LOST,
)

from db import db
from log import log
from settings import config
import remote_player.volume_step as volume_step

_cast_cache = {}
_cache_lock = threading.Lock()
_failed_cooldown = {}
_cooldown_lock = threading.Lock()
_status_cache = {}
_status_cache_lock = threading.Lock()


class ConnectionStatusListener:
    def __init__(self, remote_player_id):
        self.remote_player_id = remote_player_id

    def new_connection_status(self, status):
        status_code = getattr(status, 'status', None) or str(status)
        if config.debug_remote_players:
            log.player(
                f'[Chromecast-DEBUG] Connection status change for player {self.remote_player_id}: {status_code}'
            )

        if status_code == CONNECTION_STATUS_CONNECTED:
            db.op.update_remote_player_status(
                remote_player_id=self.remote_player_id,
                is_online=True,
                last_seen=time.time(),
            )
        elif status_code in (
            CONNECTION_STATUS_DISCONNECTED,
            CONNECTION_STATUS_FAILED,
            CONNECTION_STATUS_LOST,
            CONNECTION_STATUS_CONNECTING,
        ):
            with _status_cache_lock:
                _status_cache.pop(self.remote_player_id, None)
            db.op.update_remote_player_status(
                remote_player_id=self.remote_player_id,
                is_online=False,
                last_seen=time.time(),
            )


class TrackCompletionListener:
    def __init__(self, cast_device, on_finished_callback):
        self.cast_device = cast_device
        self.on_finished_callback = on_finished_callback
        self._was_playing = False
        if config.debug_remote_players:
            log.player(
                f'[Chromecast-DEBUG] TrackCompletionListener initialized for cast target UUID: {cast_device.cast_info.uuid}'
            )

    def new_media_status(self, status):
        if status.player_state == 'PLAYING':
            self._was_playing = True

        if (
            self._was_playing
            and status.player_state in ('IDLE', 'UNKNOWN')
            and status.idle_reason == 'FINISHED'
        ):
            self._was_playing = False
            self.on_finished_callback()

    def new_cast_status(self, status):
        pass


def scan_remote_players():
    log.player('Starting remote player scan...')
    devices, browser = pychromecast.get_chromecasts(timeout=5)
    browser.stop_discovery()

    remote_players = []
    for device in devices:
        network_payload = {
            'host': device.cast_info.host,
            'port': device.cast_info.port,
            'uuid': str(device.cast_info.uuid),
            'cast_type': device.cast_info.cast_type,
            'model_name': device.cast_info.model_name,
            'friendly_name': device.cast_info.friendly_name,
        }

        remote_player = {
            'kind': 'chromecast',
            'device_make': device.cast_info.model_name,
            'name': device.cast_info.friendly_name,
            'connection_info_json': json.dumps(network_payload),
        }
        remote_players.append(remote_player)

    log.player(f'Scan complete. Found {len(remote_players)} players.')
    return remote_players


def _evict_cached_cast(player_uuid):
    if not player_uuid:
        return
    with _cache_lock:
        stale_device = _cast_cache.pop(player_uuid, None)
    if stale_device:
        try:
            stale_device.disconnect(timeout=1.0)
        except Exception:
            pass


def _get_cached_cast(
    connection_info,
    remote_player_id=None,
    force_refresh=False,
    respect_cooldown=False,
):
    player_uuid = connection_info.get('uuid')
    if not player_uuid:
        return None

    with _cache_lock:
        cast_device = _cast_cache.get(player_uuid)

        if cast_device and not force_refresh:
            if cast_device.socket_client and cast_device.socket_client.is_connected:
                return cast_device
            _cast_cache.pop(player_uuid, None)
        elif cast_device and force_refresh:
            _cast_cache.pop(player_uuid, None)
        else:
            cast_device = None

    if cast_device:
        try:
            cast_device.disconnect(timeout=1.0)
        except Exception:
            pass

    if respect_cooldown and not force_refresh:
        with _cooldown_lock:
            last_failed = _failed_cooldown.get(player_uuid, 0.0)
            if (time.time() - last_failed) < 30.0:
                return None

    try:
        if config.debug_remote_players:
            log.player(
                '[Chromecast-DEBUG] Requesting cast client from shared cache layer...'
            )
        cast_device = _connect(
            connection_info=connection_info,
            remote_player_id=remote_player_id,
            timeout=3.0,
        )
    except Exception as connection_error:
        with _cooldown_lock:
            _failed_cooldown[player_uuid] = time.time()
        log.player(
            f'Direct connection to host {connection_info["host"]} failed: {connection_error}'
        )
        if remote_player_id is not None:
            db.op.update_remote_player_status(
                remote_player_id=remote_player_id,
                is_online=False,
                last_seen=time.time(),
            )
        raise connection_error

    with _cooldown_lock:
        _failed_cooldown.pop(player_uuid, None)

    with _cache_lock:
        _cast_cache[player_uuid] = cast_device

    return cast_device


def _connect(connection_info, remote_player_id=None, timeout=3.0):
    device_ip = str(connection_info['host'])
    device_port = int(connection_info.get('port', 8009))

    probe_sock = socket.create_connection((device_ip, device_port), timeout=1.5)
    probe_sock.close()

    cast_info = CastInfo(
        services={HostServiceInfo(host=device_ip, port=device_port)},
        uuid=uuid.UUID(connection_info['uuid'])
        if connection_info.get('uuid')
        else None,
        model_name=connection_info.get('model_name'),
        friendly_name=connection_info.get('friendly_name'),
        host=device_ip,
        port=device_port,
        cast_type=connection_info.get('cast_type', 'cast'),
        manufacturer=None,
    )

    cast_device = pychromecast.Chromecast(cast_info=cast_info, tries=1)

    if remote_player_id is not None:
        listener = ConnectionStatusListener(remote_player_id=remote_player_id)
        cast_device.register_connection_listener(listener)

    cast_device.wait(timeout=timeout)

    if not cast_device.socket_client or not cast_device.socket_client.is_connected:
        try:
            cast_device.disconnect(timeout=1.0)
        except Exception:
            pass
        raise pychromecast.error.PyChromecastError(
            f'Timed out connecting to {device_ip}:{device_port} after {timeout}s'
        )

    if remote_player_id is not None:
        db.op.update_remote_player_status(
            remote_player_id=remote_player_id,
            is_online=True,
            last_seen=time.time(),
        )

    return cast_device


def attach_listener(connection_info, on_track_finished, remote_player_id=None):
    if not on_track_finished:
        return

    try:
        cast_device = _get_cached_cast(
            connection_info=connection_info,
            remote_player_id=remote_player_id,
            force_refresh=False,
        )
        if not cast_device:
            return

        media_controller = cast_device.media_controller
        if cast_device.app_id:
            try:
                media_controller.block_until_active(timeout=2.0)
                media_controller.update_status()
            except pychromecast.error.PyChromecastError:
                pass

        if config.debug_remote_players:
            log.player(
                f'[Chromecast-DEBUG] Re-attaching track completion listener for cast target UUID: {cast_device.cast_info.uuid}'
            )

        listener = TrackCompletionListener(cast_device, on_track_finished)
        media_controller._status_listeners = [listener]
    except Exception as error_message:
        log.player(
            f'Failed to re-attach Chromecast completion listener: {error_message}'
        )
        if remote_player_id is not None:
            db.op.update_remote_player_status(
                remote_player_id=remote_player_id,
                is_online=False,
                last_seen=time.time(),
            )


def act(remote_player, remote_action, music_session):
    connection_info = json.loads(remote_player.connection_info_json)

    if remote_action in ['play', 'next', 'previous']:
        current_audio_file = music_session.music_queue['songs'][
            music_session.music_queue['current_song_index']
        ]
        play(
            connection_info=connection_info,
            audio_file=current_audio_file,
            remote_player_id=remote_player.id,
        )
        return

    try:
        cast_device = _get_cached_cast(
            connection_info=connection_info,
            remote_player_id=remote_player.id,
        )
        if not cast_device:
            return

        media_controller = cast_device.media_controller

        if cast_device.app_id:
            try:
                media_controller.block_until_active(timeout=2.0)
                media_controller.update_status()
            except pychromecast.error.PyChromecastError as block_err:
                log.player(f'Action controller initialization timed out: {block_err}')

        current_state = media_controller.status.player_state
        has_active_session = current_state not in (None, 'UNKNOWN', 'IDLE')

        if remote_action == 'pause':
            if has_active_session:
                media_controller.pause()
        elif remote_action == 'stop':
            if has_active_session:
                media_controller.stop()
        elif remote_action.startswith('seek--'):
            if has_active_session:
                seek_target = remote_action.split('seek--')[-1]
                if seek_target.isdigit():
                    seek_seconds = int(seek_target)
                    media_controller.seek(seek_seconds)
        elif remote_action.startswith('volume--'):
            volume_target = remote_action.split('volume--')[-1]
            volume_level = float(volume_target)
            if 0.0 <= volume_level <= 1.0:
                scaled_volume = volume_level * 0.7
                cast_device.set_volume(scaled_volume)
        elif volume_step.is_action(remote_action):
            device_status = cast_device.status
            if device_status and device_status.volume_level is not None:
                current_level = float(device_status.volume_level) / 0.7
                volume_level = volume_step.apply(current_level, remote_action)
                cast_device.set_volume(volume_level * 0.7)
            else:
                log.player(
                    f'Skipped volume step, current volume unknown for {remote_player.name}'
                )

        with _status_cache_lock:
            _status_cache.pop(remote_player.id, None)
    except Exception as error_message:
        _evict_cached_cast(connection_info.get('uuid'))
        log.player(
            f'Failed to execute action {remote_action} on {remote_player.name}: {error_message}'
        )
        db.op.update_remote_player_status(
            remote_player_id=remote_player.id,
            is_online=False,
            last_seen=time.time(),
        )


def play(connection_info, audio_file, on_track_finished=None, remote_player_id=None):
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
        else None
    )

    title = audio_file.get('title', 'Unknown Title')
    artist = audio_file.get('artist', 'Unknown Artist')
    album = audio_file.get('album', 'Unknown Album')

    if config.debug_remote_players:
        log.player(
            f'[Chromecast-DEBUG] Play invocation initiated. Target IP: {connection_info["host"]}'
        )
        log.player(
            f'[Chromecast-DEBUG] Payload resolved -> title: "{title}", url: "{encoded_audio_url}"'
        )

    try:
        cast_device = _get_cached_cast(
            connection_info=connection_info,
            remote_player_id=remote_player_id,
            force_refresh=False,
        )
        if not cast_device:
            return

        try:
            cast_device.set_volume_muted(False)
        except Exception as mute_err:
            log.player(f'Failed to un-mute Chromecast target device: {mute_err}')

        if cast_device.app_id == pychromecast.config.APP_MEDIA_RECEIVER:
            try:
                cast_device.media_controller.update_status()
                status = cast_device.media_controller.status
                if status.content_id == encoded_audio_url and status.player_state in (
                    'PLAYING',
                    'BUFFERING',
                ):
                    if config.debug_remote_players:
                        log.player(
                            '[Chromecast-DEBUG] Target file is already active on device. Updating tracking listener and skipping redundant initialization.'
                        )
                    if on_track_finished:
                        listener = TrackCompletionListener(
                            cast_device, on_track_finished
                        )
                        cast_device.media_controller._status_listeners = [listener]
                    if remote_player_id is not None:
                        with _status_cache_lock:
                            _status_cache.pop(remote_player_id, None)
                    return
            except Exception:
                pass

        if config.debug_remote_players:
            log.player(
                f'[Chromecast-DEBUG] Acquired cast connection. Initializing Default Media Receiver application (App ID: {pychromecast.config.APP_MEDIA_RECEIVER})'
            )
        cast_device.start_app(pychromecast.config.APP_MEDIA_RECEIVER)
        media_controller = cast_device.media_controller

        try:
            if config.debug_remote_players:
                log.player(
                    '[Chromecast-DEBUG] Blocking thread until media controller channel is active...'
                )
            media_controller.block_until_active(timeout=5.0)
            media_controller.update_status()

            if media_controller.is_active:
                status = media_controller.status
                if config.debug_remote_players:
                    log.player(
                        f'[Chromecast-DEBUG] Media channel verified active. Existing app player state: {status.player_state}'
                    )
                if (
                    status.content_id == encoded_audio_url
                    and status.player_state == 'PAUSED'
                ):
                    if on_track_finished:
                        listener = TrackCompletionListener(
                            cast_device, on_track_finished
                        )
                        media_controller._status_listeners = [listener]
                    media_controller.play()
                    if remote_player_id is not None:
                        with _status_cache_lock:
                            _status_cache.pop(remote_player_id, None)
                    return
        except pychromecast.error.PyChromecastError as block_err:
            log.player(
                f'Pre-play media controller active block timed out/failed: {block_err}'
            )

        media_metadata = {
            'metadataType': 3,
            'title': title,
            'artist': artist,
            'albumName': album,
            'images': [{'url': cover_art_url, 'width': 600, 'height': 600}]
            if cover_art_url
            else [],
        }

        if on_track_finished:
            if config.debug_remote_players:
                log.player(
                    '[Chromecast-DEBUG] Registering push event listener class onto hardware media controller channel.'
                )
            listener = TrackCompletionListener(cast_device, on_track_finished)
            media_controller._status_listeners = [listener]

        media_controller.play_media(
            url=encoded_audio_url,
            content_type='audio/mpeg',
            title=title,
            thumb=cover_art_url,
            metadata=media_metadata,
            stream_type='BUFFERED',
        )

        try:
            media_controller.block_until_active(timeout=5.0)
            media_controller.update_status()
        except pychromecast.error.PyChromecastError as block_err:
            log.player(
                f'Post-play media controller active block failed to resolve: {block_err}'
            )

        if remote_player_id is not None:
            with _status_cache_lock:
                _status_cache.pop(remote_player_id, None)
    except Exception as error_message:
        _evict_cached_cast(connection_info.get('uuid'))
        log.player(f'Play routine failed with exception: {error_message}')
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
    try:
        cast_device = _get_cached_cast(
            connection_info=connection_info,
            remote_player_id=remote_player.id,
            respect_cooldown=True,
        )
        if not cast_device:
            return {
                'position_seconds': 0,
                'is_playing': False,
                'volume': 0.0,
                'player_state': 'stopped',
            }

        try:
            cast_device.socket_client.receiver_controller.update_status()
        except Exception:
            pass

        media_controller = cast_device.media_controller

        if cast_device.app_id:
            try:
                media_controller.block_until_active(timeout=2.0)
                media_controller.update_status()
            except pychromecast.error.PyChromecastError:
                pass

        status = media_controller.status
        player_state = status.player_state
        idle_reason = status.idle_reason

        position_seconds = (
            int(status.current_time) if status.current_time is not None else 0
        )
        is_playing = player_state == 'PLAYING'

        device_status = cast_device.status
        raw_volume = (
            float(device_status.volume_level)
            if device_status and device_status.volume_level is not None
            else 0.0
        )

        unscaled_volume = raw_volume / 0.7
        normalized_volume = max(0.0, min(1.0, round(unscaled_volume, 4)))

        if player_state == 'PLAYING':
            media_status = 'playing'
        elif player_state == 'PAUSED':
            media_status = 'paused'
        elif player_state == 'BUFFERING':
            media_status = 'buffering'
        elif player_state in ('IDLE', 'UNKNOWN'):
            if idle_reason == 'FINISHED':
                media_status = 'complete'
            elif idle_reason == 'CANCELLED':
                media_status = 'stopped'
            elif idle_reason == 'INTERRUPTED':
                media_status = 'interrupted'
            elif idle_reason == 'ERROR':
                media_status = 'error'
            else:
                media_status = 'idle'
        else:
            media_status = 'stopped'

        status_result = {
            'position_seconds': position_seconds,
            'is_playing': is_playing,
            'volume': normalized_volume,
            'player_state': media_status,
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
            player_state=media_status,
            last_seen=time.time(),
        )

        return status_result
    except Exception as error_message:
        _evict_cached_cast(connection_info.get('uuid'))

        log.player(
            f'Failed to fetch status from Chromecast device {remote_player.name}: {error_message}'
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
