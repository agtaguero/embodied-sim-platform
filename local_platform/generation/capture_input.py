"""Strict worker input validation without control-plane Python dependencies."""
from dataclasses import dataclass
import math


class CaptureLimit(RuntimeError):
    pass


@dataclass
class WorkerInput:
    protocol: str
    sequence: int
    deadman: bool
    velocity_m_s: tuple
    arm: str | None = None
    frame: str | None = None
    angular_velocity_rad_s: tuple | None = None
    gripper: float | None = None

    def model_dump(self, **kwargs):
        value = dict(protocol=self.protocol, sequence=self.sequence, deadman=self.deadman, velocity_m_s=list(self.velocity_m_s))
        if self.protocol.endswith('.v2'):
            value.update(arm=self.arm, frame=self.frame, angular_velocity_rad_s=list(self.angular_velocity_rad_s), gripper=self.gripper)
        return value

    def bounded_velocity(self):
        if any(abs(v) > .1 for v in self.velocity_m_s) or math.sqrt(sum(v*v for v in self.velocity_m_s)) > .15:
            raise ValueError('输入速度须每轴不超过 0.1 m/s，合速度不超过 0.15 m/s')
        if self.angular_velocity_rad_s is not None:
            if any(abs(v) > .5 for v in self.angular_velocity_rad_s) or math.sqrt(sum(v*v for v in self.angular_velocity_rad_s)) > .75:
                raise ValueError('角速度须每轴不超过 0.5 rad/s，合速度不超过 0.75 rad/s')
        return self.velocity_m_s


def worker_packet(raw, protocol):
    if not isinstance(raw, dict) or raw.get('protocol', 'local-capture-input.v1') != protocol:
        raise ValueError('Input protocol differs from registered capture backend')
    fields = {'protocol', 'sequence', 'deadman', 'velocity_m_s'}
    if protocol == 'local-capture-input.v2':
        fields |= {'arm', 'frame', 'angular_velocity_rad_s', 'gripper'}
    if set(raw) - fields or fields - {'protocol'} - set(raw):
        raise ValueError('Missing or unexpected device input fields')
    if type(raw['sequence']) is not int or not 1 <= raw['sequence'] <= 100000 or type(raw['deadman']) is not bool:
        raise ValueError('Invalid capture sequence or deadman')
    def number(value):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError('Device input must be finite numbers')
        return float(value)
    def vector(value):
        if not isinstance(value, (tuple, list)) or len(value) != 3:
            raise ValueError('Device vectors must have three finite components')
        return tuple(number(v) for v in value)
    packet = WorkerInput(protocol, raw['sequence'], raw['deadman'], vector(raw['velocity_m_s']))
    if protocol.endswith('.v2'):
        if raw['arm'] not in {'single','left','right'} or raw['frame'] != 'world':
            raise ValueError('Unsupported input arm or coordinate frame')
        packet.arm, packet.frame = raw['arm'], raw['frame']
        packet.angular_velocity_rad_s = vector(raw['angular_velocity_rad_s'])
        packet.gripper = number(raw['gripper'])
        if not -1 <= packet.gripper <= 1:
            raise ValueError('Gripper target must be within [-1,1]')
    packet.bounded_velocity()
    return packet
