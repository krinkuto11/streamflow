import { describe, expect, it } from 'vitest'

import {
  getShadowMonitorDisplayState,
  syncShadowMonitorConfigFromStatus,
} from './shadow-monitor-status.js'

describe('shadow monitor display state', () => {
  it('syncs the saved watcher limit while preserving unsaved edits across status polls', () => {
    const config = { max_concurrent_watchers: 3 }
    const status = { max_concurrent_watchers: 4 }
    const clean = syncShadowMonitorConfigFromStatus({ config, editedConfig: config, status })
    expect(clean.editedConfig.max_concurrent_watchers).toBe(4)
    const dirty = syncShadowMonitorConfigFromStatus({
      config,
      editedConfig: { max_concurrent_watchers: 7 },
      dirtyFields: ['max_concurrent_watchers'],
      status,
    })
    expect(dirty.config.max_concurrent_watchers).toBe(4)
    expect(dirty.editedConfig.max_concurrent_watchers).toBe(7)
    expect(config.max_concurrent_watchers).toBe(3)
    expect(syncShadowMonitorConfigFromStatus({ config, editedConfig: config, status: {} }).changedConfig).toBe(false)
  })

  it('keeps unsaved form enablement separate from backend service state', () => {
    const state = getShadowMonitorDisplayState({
      status: { enabled: false, running: false },
      config: { enabled: false, has_watcher_api_key: true },
      editedConfig: { enabled: true },
    })

    expect(state.formEnabled).toBe(true)
    expect(state.serviceEnabled).toBe(false)
    expect(state.running).toBe(false)
    expect(state.serviceDescription).toBe('Disabled')
    expect(state.canUseWatcher).toBe(false)
    expect(state.canStartWatcher).toBe(true)
  })

  it('allows starting a configured disabled monitor without enabling scan actions', () => {
    const state = getShadowMonitorDisplayState({
      status: { enabled: false, running: false, configuration_required: false },
      config: { enabled: false, has_watcher_api_key: true },
      editedConfig: { enabled: false },
      actionLoading: '',
    })

    expect(state.configurationRequired).toBe(false)
    expect(state.canStartWatcher).toBe(true)
    expect(state.canUseWatcher).toBe(false)
  })

  it('can derive configured paused state from status without a separate config payload', () => {
    const state = getShadowMonitorDisplayState({
      status: {
        enabled: false,
        running: false,
        configuration_required: false,
        has_watcher_api_key: true,
      },
      editedConfig: { enabled: false },
      actionLoading: '',
    })

    expect(state.hasKey).toBe(true)
    expect(state.configurationRequired).toBe(false)
    expect(state.canStartWatcher).toBe(true)
    expect(state.serviceLabel).toBe('Stopped')
  })

  it('treats a running backend with disabled config as stale instead of healthy running', () => {
    const state = getShadowMonitorDisplayState({
      status: { enabled: false, running: true },
      config: { enabled: false, has_watcher_api_key: true },
      editedConfig: { enabled: false },
    })

    expect(state.backendRunning).toBe(true)
    expect(state.running).toBe(false)
    expect(state.staleRunning).toBe(true)
    expect(state.serviceLabel).toBe('Stopped')
    expect(state.canStopWatcher).toBe(true)
  })

  it('uses backend loop status ahead of unsaved form values', () => {
    const state = getShadowMonitorDisplayState({
      status: {
        enabled: true,
        running: true,
        dry_run: false,
        watch_mode: 'periodic',
        loop_detection_enabled: true,
        loop_probe_duration_seconds: 180,
        loop_detection_gates: {
          next_stream_pre_probe_required: true,
          next_stream_pre_probe_enabled: true,
          switch_gate_satisfied: true,
        },
      },
      config: { has_watcher_api_key: true },
      editedConfig: {
        dry_run: true,
        watch_mode: 'continuous',
        loop_detection_enabled: false,
        loop_probe_duration_seconds: 60,
      },
    })

    expect(state.running).toBe(true)
    expect(state.serviceDryRun).toBe(false)
    expect(state.watchMode).toBe('periodic')
    expect(state.loopDetectionEnabled).toBe(true)
    expect(state.loopProbeDurationSeconds).toBe(180)
    expect(state.loopSwitchRequiresPreProbe).toBe(true)
    expect(state.nextStreamPreProbeEnabled).toBe(true)
    expect(state.loopSwitchGateSatisfied).toBe(true)
  })

  it('marks enabled loop detection as switch-gated until next-stream pre-probe is enabled', () => {
    const state = getShadowMonitorDisplayState({
      status: {
        enabled: true,
        running: true,
        loop_detection_enabled: true,
        loop_detection_gates: {
          next_stream_pre_probe_required: true,
          next_stream_pre_probe_enabled: false,
          switch_gate_satisfied: false,
        },
      },
      config: { has_watcher_api_key: true },
      editedConfig: {
        loop_detection_enabled: true,
        next_stream_pre_probe_enabled: false,
      },
    })

    expect(state.loopDetectionEnabled).toBe(true)
    expect(state.loopSwitchRequiresPreProbe).toBe(true)
    expect(state.nextStreamPreProbeEnabled).toBe(false)
    expect(state.loopSwitchGateSatisfied).toBe(false)
  })

  it('uses top-level status pre-probe state when gate details are absent', () => {
    const state = getShadowMonitorDisplayState({
      status: {
        enabled: true,
        running: true,
        has_watcher_api_key: true,
        loop_detection_enabled: true,
        loop_switch_requires_pre_probe: true,
        next_stream_pre_probe_enabled: true,
      },
      editedConfig: {
        loop_detection_enabled: false,
        next_stream_pre_probe_enabled: false,
      },
    })

    expect(state.loopDetectionEnabled).toBe(true)
    expect(state.nextStreamPreProbeEnabled).toBe(true)
    expect(state.loopSwitchGateSatisfied).toBe(true)
  })

  it('requires watcher configuration before start or scan actions', () => {
    const state = getShadowMonitorDisplayState({
      status: { enabled: true, running: false, configuration_required: true },
      config: { enabled: true, has_watcher_api_key: false },
      editedConfig: { enabled: true },
      actionLoading: '',
    })

    expect(state.configurationRequired).toBe(true)
    expect(state.canStartWatcher).toBe(false)
    expect(state.canUseWatcher).toBe(false)
    expect(state.serviceLabel).toBe('Setup required')
  })

  it('syncs service status fields into clean config and form state', () => {
    const config = {
      enabled: false,
      dry_run: true,
      watch_mode: 'periodic',
      freeze_detection_enabled: true,
      garbled_audio_detection_enabled: false,
      silent_audio_detection_enabled: false,
      offline_image_detection_enabled: false,
      loop_detection_enabled: false,
      loop_probe_duration_seconds: 120,
      next_stream_pre_probe_enabled: false,
      confirmation_count: 2,
    }
    const editedConfig = { ...config }

    const result = syncShadowMonitorConfigFromStatus({
      config,
      editedConfig,
      status: {
        enabled: true,
        dry_run: false,
        watch_mode: 'continuous',
        freeze_detection_enabled: false,
        garbled_audio_detection_enabled: true,
        silent_audio_detection_enabled: true,
        offline_image_detection_enabled: true,
        next_stream_pre_probe_enabled: true,
        loop_detection_enabled: true,
        loop_probe_duration_seconds: 180,
        loop_detection_gates: {
          next_stream_pre_probe_enabled: true,
        },
      },
    })

    expect(result.config).toMatchObject({
      enabled: true,
      dry_run: false,
      watch_mode: 'continuous',
      freeze_detection_enabled: false,
      garbled_audio_detection_enabled: true,
      silent_audio_detection_enabled: true,
      offline_image_detection_enabled: true,
      loop_detection_enabled: true,
      loop_probe_duration_seconds: 180,
      next_stream_pre_probe_enabled: true,
      confirmation_count: 2,
    })
    expect(result.editedConfig).toMatchObject(result.config)
    expect(result.changedConfig).toBe(true)
    expect(result.changedEditedConfig).toBe(true)
  })

  it('does not overwrite unsaved dirty form fields while syncing saved service state', () => {
    const result = syncShadowMonitorConfigFromStatus({
      config: {
        enabled: false,
        dry_run: true,
        watch_mode: 'periodic',
        silent_audio_detection_enabled: false,
        offline_image_detection_enabled: false,
      },
      editedConfig: {
        enabled: false,
        dry_run: true,
        watch_mode: 'periodic',
        silent_audio_detection_enabled: false,
        offline_image_detection_enabled: false,
      },
      dirtyFields: new Set(['enabled', 'silent_audio_detection_enabled']),
      status: {
        enabled: true,
        dry_run: false,
        watch_mode: 'continuous',
        silent_audio_detection_enabled: true,
        offline_image_detection_enabled: true,
      },
    })

    expect(result.config).toMatchObject({
      enabled: true,
      dry_run: false,
      watch_mode: 'continuous',
      silent_audio_detection_enabled: true,
      offline_image_detection_enabled: true,
    })
    expect(result.editedConfig).toMatchObject({
      enabled: false,
      dry_run: false,
      watch_mode: 'continuous',
      silent_audio_detection_enabled: false,
      offline_image_detection_enabled: true,
    })
  })
})

describe('demote_faulty_stream_on_switch status sync', () => {
  it('syncs the saved Move Faulty Stream Down value from service status', () => {
    const config = { demote_faulty_stream_on_switch: false }
    const result = syncShadowMonitorConfigFromStatus({
      config,
      editedConfig: { ...config },
      status: { demote_faulty_stream_on_switch: true },
    })

    expect(result.config.demote_faulty_stream_on_switch).toBe(true)
    expect(result.editedConfig.demote_faulty_stream_on_switch).toBe(true)
    expect(result.changedConfig).toBe(true)
  })
})
