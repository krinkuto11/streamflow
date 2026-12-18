export const watcherLimitField = {
  key: 'max_concurrent_watchers',
  label: 'Max concurrent watchers',
  suffix: 'channels',
  defaultValue: 2,
  min: 1,
  max: 10,
  help: 'Choose how many eligible channels Shadow Monitor can check at once (1–10). Multiple viewers on one channel share a slot. Higher limits can increase CPU and network use.',
}

export const shadowMonitorNumberFields = [
  watcherLimitField,
  {
    key: 'viewer_left_grace_seconds',
    label: 'Viewer Grace',
    suffix: 'sec',
    defaultValue: 5,
    min: 0,
    max: 10,
    help: 'How long Shadow keeps a channel in grace after the real viewer disappears before it releases the watcher. Use 3-5 seconds for frequent channel switching to protect provider/profile limits.',
  },
]

export const validShadowNumber = (field, value) => (
  Number.isInteger(value) && value >= field.min && value <= field.max
)

export const shadowMonitorThresholdFields = []
