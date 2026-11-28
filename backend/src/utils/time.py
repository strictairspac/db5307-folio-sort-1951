from datetime import UTC, datetime, timedelta


def utc_time(seconds=0):
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec='seconds')


def utc_now():
    return datetime.now(UTC)


def stamp(moment=None):
    """UTC timestamp with microseconds, used where expiry precision matters."""
    return (moment or utc_now()).isoformat(timespec='microseconds')


def parse_stamp(value):
    return datetime.fromisoformat(value)
