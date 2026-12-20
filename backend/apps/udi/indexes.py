"""Prepare channel and stream indexes before publishing the refreshed inventory."""

from dataclasses import dataclass


@dataclass(frozen=True)
class StreamIndexes:
    rows: list
    by_id: dict
    by_url: dict
    valid_ids: set
    by_account: dict
    accounts: dict
    has_custom: bool

    @classmethod
    def build(cls, rows, account_for_stream):
        by_id = {}
        by_url = {}
        by_account = {}
        accounts = {}
        has_custom = False
        for row in rows:
            key = row.get('id')
            url = row.get('url')
            if url:
                by_url[url] = row
            if row.get('is_custom'):
                has_custom = True
            if key is not None:
                by_id[key] = row
                account = account_for_stream(row)
                if account is not None:
                    accounts[key] = account
                    by_account.setdefault(account, []).append(row)
        return cls(rows, by_id, by_url, set(by_id), by_account, accounts, has_custom)


@dataclass(frozen=True)
class ChannelIndexes:
    rows: list
    by_id: dict
    by_group: dict

    @classmethod
    def build(cls, rows):
        by_id = {}
        by_group = {}
        for row in rows:
            key = row.get('id')
            if key is not None:
                by_id[key] = row
            group = row.get('channel_group_id')
            if group is not None:
                by_group.setdefault(group, []).append(row)
        return cls(rows, by_id, by_group)
