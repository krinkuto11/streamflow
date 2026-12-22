#!/usr/bin/env python3
"""Track dead streams in SQLite using the URL as the source identity."""

import os
from pathlib import Path
from typing import Dict, Iterable, Optional

from apps.core.logging_config import setup_logging
from apps.core.log_sanitizer import channel_ref, scrub_urls, stream_context, stream_ref
from apps.database.manager import get_db_manager

logger = setup_logging(__name__)
CONFIG_DIR = Path(os.environ.get('CONFIG_DIR', '/app/data'))


class DeadStreamsTracker:
    """Tracks dead streams utilizing a unified SQL Database backend."""
    
    def __init__(self, tracker_file=None):
        """Initialize the dead streams tracker using the DatabaseManager."""
        self.db = get_db_manager()
    
    def _load_dead_streams(self) -> Dict[str, Dict]:
        """Deprecated."""
        return self.db.get_dead_streams(as_dict=True)
    
    def _save_dead_streams(self):
        """Deprecated."""
        pass
    
    def mark_as_dead(self, stream_url: str, stream_id: int, stream_name: str, channel_id: int = None, reason: str = 'unknown') -> bool:
        """Mark a stream as dead in the database."""
        try:
            res = self.db.mark_stream_dead(stream_url, stream_id, stream_name, channel_id, reason)
            if res:
                logger.info(
                    f"Marked stream as dead: "
                    f"{stream_context(stream_id=stream_id, stream_url=stream_url, channel_id=channel_id, reason=reason)}"
                )
            return res
        except Exception as e:
            logger.error(f"Error marking stream as dead: {scrub_urls(e)}")
            return False
    
    def update_dead_reason(self, stream_url: str, reason: str, channel_id: int = None) -> bool:
        """Update the reason for an already-dead stream without logging sensitive stream details."""
        try:
            return self.db.update_dead_stream_reason(stream_url, reason, channel_id)
        except Exception as e:
            logger.error(f"Error updating dead stream reason: {e}")
            return False

    def mark_as_alive(self, stream_url: str) -> bool:
        """Mark a stream as alive (remove from dead streams)."""
        try:
            stream_info = self.db.get_dead_stream_info(stream_url)
            if stream_info:
                if not self.db.remove_dead_stream(stream_url):
                    return False
                logger.info(f"Revived stream: {stream_ref(stream_info.get('stream_id'), stream_url)}")
            return True
        except Exception as e:
            logger.error(f"Error marking stream as alive: {scrub_urls(e)}")
            return False
    
    def is_dead(self, stream_url: str) -> bool:
        """Check if a stream is marked as dead."""
        try:
            return self.db.is_stream_dead(stream_url)
        except Exception as e:
            logger.error(f"Error checking dead stream state: {scrub_urls(e)}")
            return False
    
    def get_dead_reason(self, stream_url: str) -> Optional[str]:
        """Get the reason why a stream was marked as dead."""
        return self.db.get_dead_stream_reason(stream_url)

    def get_dead_stream_reasons(self, urls: Optional[Iterable[str]] = None) -> Dict[str, Optional[str]]:
        """Snapshot URL/reason pairs for one matching or filtering pass."""
        return self.db.get_dead_stream_reasons(urls)

    def is_offline(self, stream_url: str) -> bool:
        """Check if a stream is specifically 'offline'."""
        return self.get_dead_reason(stream_url) == 'offline'
    
    def get_dead_streams(self) -> Dict[str, Dict]:
        """Get all dead streams as dictionary."""
        return self.db.get_dead_streams(as_dict=True)
    
    def get_dead_streams_count_for_channel(self, channel_id: int) -> int:
        """Count dead streams for a channel."""
        return self.db.count_dead_streams_for_channel(channel_id)
    
    def get_dead_streams_for_channel(self, channel_id: int) -> Dict[str, Dict]:
        """Get dead streams for a channel."""
        return self.db.get_dead_streams_for_channel(channel_id, as_dict=True)
    
    def remove_dead_streams_by_channel_id(self, channel_id: int) -> int:
        try:
            removed = self.db.reset_dead_streams_for_channel(channel_id)
            if removed:
                logger.info("Removed %d tracked stream(s) for %s before refresh", removed, channel_ref(channel_id))
            return removed
        except Exception as exc:
            logger.error("Could not reset dead streams for %s (%s)", channel_ref(channel_id), type(exc).__name__)
            return 0
    
    def remove_dead_streams_for_channel(self, channel_stream_urls: set) -> int:
        try:
            return self.db.reset_dead_streams_for_urls(channel_stream_urls)
        except Exception as exc:
            logger.error("Could not reset tracked channel URLs (%s)", type(exc).__name__)
            return 0
    
    def cleanup_removed_streams(self, current_stream_urls: set, channel_id: Optional[int] = None) -> int:
        """Remove tracker entries for streams no longer in the provider's playlist.

        When ``channel_id`` is supplied, cleanup is scoped to that channel's
        tracker entries. Global playlist refreshes intentionally omit it so
        entries for streams missing from the full refreshed playlist are cleaned.

        A channel snapshot can omit a source deliberately removed for silence.
        Keep the exclusion until an audio check proves recovery or a global
        refresh confirms that the source has disappeared from the playlist.
        'low_quality' streams are intentionally absent from the channel because
        they were culled by the profile's quality thresholds — the URL still
        exists in the M3U source.  Clearing their tracker entry would cause the
        channel to appear empty on the next run: the checker removes them from
        the channel, then cleanup_removed_streams clears the tracker, then the
        next run sees no streams to check.
        """
        try:
            removed = self.db.cleanup_missing_dead_streams(current_stream_urls, channel_id)
            if removed:
                scope = channel_ref(channel_id) if channel_id is not None else "playlist"
                logger.info("Removed %d missing dead stream(s) from %s", removed, scope)
            return removed
        except Exception as exc:
            # SQL exceptions can contain every bound URL and stream name.
            logger.error("Dead stream cleanup rolled back (%s)", type(exc).__name__)
            return 0
    
    def clear_all_dead_streams(self) -> int:
        try:
            count = self.db.clear_all_dead_streams()
            if count > 0:
                logger.info(f"🔄 Clearing ALL {count} dead stream(s) from tracker")
            return count
        except Exception as e:
            logger.error(f"❌ Error clearing all dead streams: {e}")
            return 0
