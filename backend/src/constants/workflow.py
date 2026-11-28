from enum import StrEnum


class Role(StrEnum):
    OPERATOR = 'operator'
    REVIEWER = 'reviewer'
    VIEWER = 'viewer'


class Status(StrEnum):
    QUEUED = 'queued'
    RUNNING = 'running'
    COMPLETE = 'complete'
    FAILED = 'failed'


class ReservationStatus(StrEnum):
    WAITING = 'waiting'
    HELD = 'held'
    SIGNED = 'signed'
    EXPIRED = 'expired'
    RELEASED = 'released'
