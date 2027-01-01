# A volume step is one press of a volume key, relative to wherever the device is now.
# Clients can't reliably know a device's current volume, so they send steps
# and the player modules apply them to the volume read from the device.

ACTION_PREFIX = 'volume-step--'
STEP_SIZE = 0.05


def to_action(steps: int):
    return f'{ACTION_PREFIX}{steps}'


def is_action(remote_action: str):
    return remote_action.startswith(ACTION_PREFIX)


def parse_delta(remote_action: str):
    return int(remote_action.removeprefix(ACTION_PREFIX)) * STEP_SIZE


def apply(volume_level: float, remote_action: str):
    return max(0.0, min(1.0, round(volume_level + parse_delta(remote_action), 4)))
