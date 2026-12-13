"""Run-local channel rules for discovery, validation and match previews."""

import re
from collections import defaultdict
from functools import lru_cache
from typing import NamedTuple, Optional

from apps.automation.intentional_user_regex import compile_user_regex
from apps.core.logging_config import setup_logging

logger = setup_logging(__name__)
_WHITESPACE = re.compile(r"(?<!\\) +")
_CATCH_ALL = {".*", "^.*$", ".+", "^.+$"}


def _search_pattern(pattern, channel_name):
    substituted = pattern.replace("CHANNEL_NAME", re.escape(channel_name))
    return _WHITESPACE.sub(r"\\s+", substituted)


@lru_cache(maxsize=50000)
def _compile_stream_search_regex(pattern: str, channel_name: str, case_sensitive: bool) -> re.Pattern:
    """Only compiled expressions are cached. Never cache validation or channel settings."""
    return compile_user_regex(_search_pattern(pattern, channel_name), case_sensitive=case_sensitive)


class RegexRule(NamedTuple):
    pattern: str
    compiled: re.Pattern
    accounts: frozenset
    priority: int


class ChannelRules(NamedTuple):
    tvg_id: Optional[str]
    order: tuple
    regex: tuple

    def match_details(self, name, account, tvg_id, *, preview=False):
        """Discovery priorities use the first rule. Live previews show the highest priority."""
        for method in self.order:
            if method == "tvg" and self.tvg_id and self.tvg_id == tvg_id:
                priority = 0 if preview and self.order[0] != "tvg" else 1000
                return "tvg_id", priority, None
            if method != "regex":
                continue

            matched = False
            best_priority = 0
            best_pattern = None
            for rule in self.regex:
                if rule.accounts and (account is None or account not in rule.accounts):
                    continue
                if rule.compiled.search(name):
                    if not preview:
                        return "regex", rule.priority, rule.pattern
                    matched = True
                    if rule.priority >= best_priority:
                        best_priority, best_pattern = rule.priority, rule.pattern
            if matched:
                return "regex", best_priority, best_pattern
        return None


def prepare_channel(config, *, name, tvg_id, order, case_sensitive, is_dangerous_regex=None):
    """Prepare effective rules once. API callers must validate the expanded expression."""
    match_tvg = config.get("match_by_tvg_id", False)
    patterns = config.get("regex_patterns")
    if patterns is None:
        patterns = [
            {"pattern": value, "m3u_accounts": config.get("m3u_accounts")}
            for value in config.get("regex", [])
        ]

    rules = []
    if "regex" in order and config.get("enabled", True):
        for entry in patterns:
            if isinstance(entry, str):
                entry = {"pattern": entry}
            if not isinstance(entry, dict):
                continue
            pattern = entry.get("pattern")
            if not isinstance(pattern, str) or not pattern or (match_tvg and pattern in _CATCH_ALL):
                continue
            try:
                if is_dangerous_regex is None:
                    compiled = _compile_stream_search_regex(pattern, name, case_sensitive)
                else:
                    # Keep unsaved previews out of the discovery cache.
                    expanded = _search_pattern(pattern, name)
                    if is_dangerous_regex(expanded):
                        continue
                    compiled = compile_user_regex(expanded, case_sensitive=case_sensitive)
            except re.error as exc:
                if is_dangerous_regex is None:
                    logger.error("Invalid regex pattern for %s: %s", name, exc)
                continue
            rules.append(RegexRule(
                pattern, compiled, frozenset(entry.get("m3u_accounts") or ()), entry.get("priority", 0)
            ))

    return ChannelRules(tvg_id if match_tvg and "tvg" in order else None, tuple(order), tuple(rules))


class MatchPlan:
    """Read-only after construction. Share across workers for one discovery or preview."""

    def __init__(self, channels):
        self._position = {channel: i for i, channel in enumerate(channels)}
        self._by_tvg = defaultdict(list)
        self._by_account = defaultdict(list)
        self._unrestricted = []
        for channel, rules in channels.items():
            if rules.tvg_id:
                self._by_tvg[rules.tvg_id].append(channel)
            for rule in rules.regex:
                item = (channel, rule.compiled.search)
                if rule.accounts:
                    for account in rule.accounts:
                        if account is not None:
                            self._by_account[account].append(item)
                else:
                    self._unrestricted.append(item)

    def match(self, name, account, tvg_id):
        # Only membership matters here. Resolve priority separately for detailed results.
        matched = set(self._by_tvg.get(tvg_id, ()))
        for bucket in (self._unrestricted, self._by_account.get(account, ())):
            for channel, search in bucket:
                if channel not in matched and search(name):
                    matched.add(channel)
        if len(matched) < 2:
            return list(matched)
        return sorted(matched, key=self._position.__getitem__)
