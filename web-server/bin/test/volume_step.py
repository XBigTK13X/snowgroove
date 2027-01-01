import json
from unittest.mock import MagicMock, PropertyMock

import pytest

import remote_player.chromecast as chromecast
import remote_player.sonos as sonos
import remote_player.virtual as virtual
import remote_player.volume_step as volume_step


def make_remote_player(**connection_info):
    player = MagicMock()
    player.connection_info_json = json.dumps(connection_info)
    return player


def chromecast_step(monkeypatch, device_level, steps):
    cast_device = MagicMock()
    cast_device.app_id = None
    cast_device.status.volume_level = device_level
    monkeypatch.setattr(chromecast, '_get_cached_cast', lambda **kwargs: cast_device)
    monkeypatch.setattr(chromecast, 'db', MagicMock())
    chromecast.act(make_remote_player(uuid='a'), volume_step.to_action(steps), None)
    return cast_device.set_volume


@pytest.mark.parametrize(
    'device_level,steps,expected',
    [
        (0.35, 1, 0.385),
        (0.35, -2, 0.28),
        (0.0, 1, 0.035),
        (0.0, -1, 0.0),
        (0.7, 1, 0.7),
        (0.68, 40, 0.7),
        (1.0, 1, 0.7),
    ],
)
def test_chromecast_steps_from_device_volume(
    monkeypatch, device_level, steps, expected
):
    set_volume = chromecast_step(monkeypatch, device_level, steps)
    set_volume.assert_called_once()
    assert set_volume.call_args.args[0] == pytest.approx(expected, abs=0.0001)
    assert set_volume.call_args.args[0] <= 0.7


def test_chromecast_unknown_volume_is_left_alone(monkeypatch):
    chromecast_step(monkeypatch, None, 1).assert_not_called()


@pytest.mark.parametrize('steps,expected', [(1, 5), (-1, -5), (3, 15), (-7, -35)])
def test_sonos_sends_relative_volume(monkeypatch, steps, expected):
    device = MagicMock()
    absolute_volume = PropertyMock()
    type(device).volume = absolute_volume
    monkeypatch.setattr(sonos, '_get_soco_player', lambda host: device)
    monkeypatch.setattr(sonos, 'db', MagicMock())
    sonos.act(make_remote_player(host='a'), volume_step.to_action(steps), None)
    device.set_relative_volume.assert_called_once_with(expected)
    absolute_volume.assert_not_called()


def test_virtual_steps_follow_outside_changes():
    player = make_remote_player(virtual_id='volume-step-test')
    virtual.act(player, 'volume--0.3', None)
    virtual.act(player, 'volume--0.6', None)
    virtual.act(player, volume_step.to_action(1), None)
    assert virtual._get_player_instance(player).volume == pytest.approx(0.65)
    virtual.act(player, volume_step.to_action(-50), None)
    assert virtual._get_player_instance(player).volume == 0.0
