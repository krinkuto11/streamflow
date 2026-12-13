"""Read-only channel identities shared by viewer and playback monitoring."""

from types import MappingProxyType


def index_channels(channels):
    by_uuid, by_id = {}, {}
    for channel in channels or ():
        if not isinstance(channel, dict):
            continue
        # The UDI can replace metadata in-place. Preserve a consistent identity
        # for readers holding the previous indexes after the lock is released.
        identity = MappingProxyType({key: channel.get(key) for key in ('id', 'uuid', 'name')})
        if identity['uuid']:
            by_uuid[str(identity['uuid'])] = identity
        if identity['id'] is not None:
            try:
                by_id[int(identity['id'])] = identity
            except (TypeError, ValueError):
                pass
    return MappingProxyType(by_uuid), MappingProxyType(by_id)


def monitoring_channels(udi):
    """Also support lightweight UDI adapters exposing only get_channels()."""
    if callable(getattr(type(udi), 'get_monitoring_channels', None)):
        return udi.get_monitoring_channels()
    return index_channels(udi.get_channels())
