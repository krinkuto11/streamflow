import { createVisiblePoller } from './visible-poller.js'

export function createShadowMonitorPoller({ api, onConfig, onStatus, ...options }) {
  let needsConfig = true
  const poller = createVisiblePoller({
    ...options,
    intervalMs: 5000,
    poll: async signal => {
      const requests = [api.getStatus({ signal })]
      if (needsConfig) requests.push(api.getConfig({ signal }))
      // Even if one fails, wait for both reads before retrying.
      const [status, config] = await Promise.allSettled(requests)
      if (signal.aborted) return
      if (status.status === 'rejected') throw status.reason
      if (config?.status === 'rejected') throw config.reason
      if (config) {
        onConfig(config.value.data || {})
        needsConfig = false
      }
      onStatus(status.value.data || {})
    },
  })
  return {
    ...poller,
    requestConfig() { needsConfig = true },
  }
}
