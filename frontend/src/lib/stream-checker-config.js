function updateField(config, path, value) {
  const keys = path.split('.')
  if (keys.some(key => !key || ['__proto__', 'constructor', 'prototype'].includes(key))) return config
  const next = structuredClone(config)
  let current = next
  for (const key of keys.slice(0, -1)) {
    if (!current[key] || typeof current[key] !== 'object' || Array.isArray(current[key])) {
      current[key] = {}
    }
    current = current[key]
  }
  current[keys.at(-1)] = value
  return next
}

export function streamCheckerConfigReducer(state, action) {
  switch (action.type) {
    case 'loaded':
      return { ...state, config: action.config }
    case 'edit':
      return { ...state, draft: state.config }
    case 'change':
      return state.draft ? { ...state, draft: updateField(state.draft, action.path, action.value) } : state
    case 'cancel':
      return { ...state, draft: null }
    case 'saved':
      return { config: action.config, draft: null }
    case 'queueSaved': {
      // The queue toolbar saves independently, even during a settings edit.
      const merge = config => config && { ...config, queue: { ...config.queue, ...action.queue } }
      return { config: merge(state.config), draft: merge(state.draft) }
    }
    default:
      return state
  }
}
