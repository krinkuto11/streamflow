export async function saveSettingsChanges(names, values, apis) {
  const operations = {
    automation: () => apis.automation.updateConfig(values.automation),
    scheduling: () => apis.scheduling.updateConfig(values.scheduling),
    monitoring: () => apis.monitoring.updateSettings(values.monitoring),
    connection: () => apis.connection.updateConfig(values.connection),
    openstream: () => apis.openstream.updateConfig(values.openstream),
    playback: () => apis.playback.updateConfig(values.playback),
  }

  const results = await Promise.allSettled(names.map(async name => operations[name]()))
  return {
    saved: names.filter((_, index) => results[index].status === 'fulfilled'),
    failed: names.filter((_, index) => results[index].status === 'rejected'),
  }
}
