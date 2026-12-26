"""Persist profile choices without changing older profiles or hidden controls."""
from copy import deepcopy

import pytest

from apps.api.schemas import AutomationProfileCreateSchema, AutomationProfileUpdateSchema
from apps.automation.automation_config_manager import AutomationConfigManager
from apps.core.exceptions import ValidationError


INTERVALS = {'enabled': True, 'stable_hours': 12, 'full_hours': 24}
POLICIES = {
    'adaptive_intervals': INTERVALS,
    'reliability_enabled': True,
    'reliability_min_checks': 9,
    'reliability_weight': 0.18,
}


@pytest.mark.parametrize('schema', [AutomationProfileCreateSchema, AutomationProfileUpdateSchema])
def test_old_profile_does_not_acquire_new_policies_on_save(schema):
    incoming = {'name': 'Daytime', 'stream_checking': {'enabled': True, 'grace_period': False}}
    assert schema.from_payload(deepcopy(incoming)).profile_data == incoming


@pytest.mark.parametrize('schema', [AutomationProfileCreateSchema, AutomationProfileUpdateSchema])
@pytest.mark.parametrize('bad', [
    {'adaptive_intervals': {}}, {'adaptive_intervals': None},
    {'adaptive_intervals': dict(INTERVALS, enabled='false')},
    {'adaptive_intervals': dict(INTERVALS, full_hours=8)},
    {'adaptive_intervals': dict(INTERVALS, stable_hours=0)},
    {'adaptive_intervals': dict(INTERVALS, full_hours=169)},
    {'reliability_enabled': 'off'}, {'reliability_min_checks': 4}, {'reliability_min_checks': 31},
    {'reliability_min_checks': 6.1}, {'reliability_weight': True}, {'reliability_weight': 0.251},
    {'reliability_weight': float('nan')},
])
def test_invalid_profile_rules_are_rejected_before_save(schema, bad):
    with pytest.raises(ValidationError):
        schema.from_payload({'name': 'Test', 'stream_checking': bad})


def test_persisted_options_survive_common_edits_and_explicit_disable():
    initial = {'name': 'Test', 'stream_checking': {
        **deepcopy(POLICIES), 'enabled': True, 'grace_period': True, 'provider_stream_limit': 4,
        'silent_audio_check_enabled': False, 'silent_audio_action': 'demote',
    }}
    config = AutomationConfigManager()
    pid = config.create_profile(AutomationProfileCreateSchema.from_payload(initial).profile_data)
    assert pid
    before = config.get_profile(pid)['stream_checking']
    assert all(before[k] == v for k, v in POLICIES.items())

    def update(**fields):
        changes = AutomationProfileUpdateSchema.from_payload({'stream_checking': fields}).profile_data
        assert config.update_profile(pid, changes)
        return config.get_profile(pid)['stream_checking']

    assert update(grace_period=False) == dict(before, grace_period=False)
    assert update(reliability_enabled=False, adaptive_intervals=dict(INTERVALS, enabled=False)) == dict(
        before, grace_period=False, reliability_enabled=False, adaptive_intervals=dict(INTERVALS, enabled=False))
