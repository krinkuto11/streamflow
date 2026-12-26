import axios from 'axios';
import { ConditionalStatusCache } from '@/lib/conditional-status.js';

const statusCache = new ConditionalStatusCache();

// Create axios instance with default config
// Use /api path since both frontend and backend are served from the same origin
const baseURL = '/api';

export const api = axios.create({
  baseURL,
  timeout: 30000,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Request interceptor
api.interceptors.request.use(
  (config) => {
    return statusCache.prepare(config);
  },
  (error) => {
    return Promise.reject(error);
  }
);

// Response interceptor for error handling
api.interceptors.response.use(
  (response) => {
    const accepted = statusCache.accept(response);
    if (accepted) return accepted;
    const headers = axios.AxiosHeaders.from(response.config.headers);
    headers.delete('If-None-Match');
    const config = { ...response.config, headers, _statusUnconditional: true };
    return api.request(config);
  },
  (error) => {
    if ([401, 403].includes(error.response?.status)) statusCache.clear();
    return Promise.reject(error);
  }
);

// API methods
export const automationAPI = {
  previewScores: (payload, options = {}) => api.post('/automation/score-preview', payload, options),
  getScoreChannels: (options = {}) => api.get('/automation/score-preview/channels', options),
  // Status and Control
  getStatus: (options) => api.get('/automation/status', options),
  getRefreshAttempts: () => api.get('/m3u-refresh/attempts'),
  resolveRefreshAttempt: (resolution) => api.post('/m3u-refresh/attempts/resolve', resolution),
  start: () => api.post('/automation/start'),
  stop: () => api.post('/automation/stop'),
  abortRun: () => api.post('/automation/abort-run'),
  pauseRun: run_id => api.post('/automation/pause-run', { run_id }),
  resumeRun: run_id => api.post('/automation/resume-run', { run_id }),
  discardRun: run_id => api.post('/automation/discard-run', { run_id }),
  runCycle: (data) => api.post('/automation/trigger', data),  // Trigger immediate automation cycle
  trigger: () => api.post('/automation/trigger'),

  // Configuration
  getConfig: (options) => api.get('/automation/config', options),
  updateConfig: (config) => api.put('/automation/config', config),

  // Global Settings
  getGlobalSettings: () => api.get('/settings/automation/global'),
  updateGlobalSettings: (settings) => api.put('/settings/automation/global', settings),

  // Profiles
  getProfiles: (options) => api.get('/automation/profiles', options),
  getProfileImpact: (profileId, options) => api.get('/automation/profiles/' + encodeURIComponent(profileId) + '/impact', options),
  createProfile: (profile) => api.post('/automation/profiles', profile),
  getProfile: (profileId) => api.get(`/automation/profiles/${profileId}`),
  updateProfile: (profileId, profile) => api.put(`/automation/profiles/${profileId}`, profile),
  deleteProfile: (profileId) => api.delete(`/automation/profiles/${profileId}`),
  bulkDeleteProfiles: (profileIds) => api.post('/automation/profiles/bulk-delete', { profile_ids: profileIds }),

  // Assignments
  assignChannel: (channelId, profileId) => api.post('/automation/assign/channel', { channel_id: channelId, profile_id: profileId }),
  assignChannels: (channelIds, profileId) => api.post('/automation/assign/channels', { channel_ids: channelIds, profile_id: profileId }),
  assignGroup: (groupId, profileId) => api.post('/automation/assign/group', { group_id: groupId, profile_id: profileId }),
  assignGroups: (groupIds, profileId) => api.post('/automation/assign/groups', { group_ids: groupIds, profile_id: profileId }),
  getGroupAssignments: () => api.get('/automation/assign/group'),

  // EPG Scheduled Profile Assignments
  assignEpgChannel: (channelId, profileId) => api.post('/automation/assign/epg-profile/channel', { channel_id: channelId, profile_id: profileId }),
  assignEpgChannels: (channelIds, profileId) => api.post('/automation/assign/epg-profile/channels', { channel_ids: channelIds, profile_id: profileId }),
  assignEpgGroup: (groupId, profileId) => api.post('/automation/assign/epg-profile/group', { group_id: groupId, profile_id: profileId }),
  getGroupEpgAssignments: () => api.get('/automation/assign/epg-profile/group'),

  // Automation Periods
  getPeriods: (params = undefined) => api.get('/automation/periods', params ? { params } : undefined),
  createPeriod: (period) => api.post('/automation/periods', period),
  getPeriod: (periodId) => api.get(`/automation/periods/${periodId}`),
  updatePeriod: (periodId, period) => api.put(`/automation/periods/${periodId}`, period),
  deletePeriod: (periodId) => api.delete(`/automation/periods/${periodId}`),
  assignPeriodToChannels: (periodId, channelIds, profileId, replace = false) =>
    api.post(`/automation/periods/${periodId}/assign-channels`, { channel_ids: channelIds, profile_id: profileId, replace }),
  removePeriodFromChannels: (periodId, channelIds) =>
    api.post(`/automation/periods/${periodId}/remove-channels`, { channel_ids: channelIds }),
  getPeriodChannels: (periodId) => api.get(`/automation/periods/${periodId}/channels`),
  getChannelPeriods: (channelId) => api.get(`/channels/${channelId}/automation-periods`),
  batchAssignPeriods: (channelIds, periodAssignments, replace = false) =>
    api.post('/channels/batch/assign-periods', { channel_ids: channelIds, period_assignments: periodAssignments, replace }),
  assignPeriodToGroups: (periodId, groupIds, profileId, replace = false) =>
    api.post(`/automation/periods/${periodId}/assign-groups`, { group_ids: groupIds, profile_id: profileId, replace }),
  removePeriodFromGroups: (periodId, groupIds) =>
    api.post(`/automation/periods/${periodId}/remove-groups`, { group_ids: groupIds }),
  getGroupPeriods: (groupId) => api.get(`/channels/groups/${groupId}/automation-periods`),
  getGroupConfigSummary: () => api.get('/channels/groups/config-summary'),
  batchAssignPeriodsToGroups: (groupIds, periodAssignments, replace = false) =>
    api.post('/channels/groups/batch/assign-periods', { group_ids: groupIds, period_assignments: periodAssignments, replace }),

  getBatchPeriodUsage: (channelIds) =>
    api.post('/channels/batch/period-usage', { channel_ids: channelIds }),

  // Automation Events
  getUpcomingEvents: (hours = 24, maxEvents = 100, periodId = null, forceRefresh = false) => {
    const params = new URLSearchParams({ hours: hours.toString(), max_events: maxEvents.toString() })
    if (periodId) params.append('period_id', periodId)
    if (forceRefresh) params.append('force_refresh', 'true')
    return api.get(`/automation/events/upcoming?${params.toString()}`)
  },
  invalidateEventsCache: () => api.post('/automation/events/invalidate-cache'),
};

export const jobArbiterAPI = {
  getStatus: (options) => api.get('/job-arbiter/status', options),
};

export const channelsAPI = {
  getDetails: (id, params, signal) => api.get(`/channels/${id}/details`, { params, signal }),
  /**
   * Fetch channels with optional filtering, sorting, and pagination.
   *
   * @param {Object} [params]
   * @param {string}  [params.search]    - Filter by channel name (case-insensitive substring match).
   * @param {string}  [params.sort_by]   - Sort field: 'name' (default), 'channel_number', or 'id'.
   * @param {string}  [params.sort_dir]  - Sort direction: 'asc' (default) or 'desc'.
   * @param {number}  [params.page]      - Page number (1-based). Omit for full list.
   * @param {number}  [params.per_page]  - Items per page (default 50, max 500).
   * @param {boolean} [params.include_active_profile] - Include effective automation/EPG profile summaries for list filtering.
   */
  getChannels: (params = {}) => api.get('/channels', { params }),
  getGroups: () => api.get('/channels/groups'),
  getChannelStats: (channelId) => api.get(`/channels/${channelId}/stats`),
  getLogo: (logoId) => api.get(`/channels/logos/${logoId}`),
  getLogoCached: (logoId) => `/api/channels/logos/${logoId}/cache`,

  // Alias used by RegexTableRow logo loading
  getChannelLogo: (logoId) => api.get(`/channels/logos/${logoId}`),

  /**
   * Resolve the currently active automation profile and EPG override for a channel.
   * Uses the same resolution hierarchy the stream checker uses.
   * Lazy — intended for on-demand tooltip fetches.
   */
  getChannelActiveProfile: (channelId) => api.get(`/channels/${channelId}/active-profile`),
};

export const channelOrderAPI = {
  getOrder: () => api.get('/channel-order'),
  setOrder: (order) => api.put('/channel-order', { order }),
  clearOrder: () => api.delete('/channel-order'),
};

export const regexAPI = {
  getPatterns: () => api.get('/regex-patterns'),
  addPattern: (pattern) => api.post('/regex-patterns', pattern),
  deletePattern: (channelId) => api.delete(`/regex-patterns/${channelId}`),
  getGroupConfig: (groupId) => api.get(`/channels/groups/${groupId}/regex-config`),
  saveGroupConfig: (groupId, config) => api.post(`/channels/groups/${groupId}/regex-config`, config),
  deleteGroupConfig: (groupId) => api.delete(`/channels/groups/${groupId}/regex-config`),
  testPattern: (data) => api.post('/test-regex', data),
  testPatternLive: (data) => api.post('/test-regex-live', data),
  /**
   * Import patterns from a canonical JSON object.
   * Fully replaces all existing patterns.
   */
  importPatterns: (patterns) => api.post('/regex-patterns/import', patterns),
  // The original endpoints retain their unwrapped, full-replacement contract.
  exportPatterns: () => api.get('/regex-patterns/export'),
  exportWithIdentity: () => api.get('/regex-patterns/export?inventory=1', { timeout: 60000 }),
  previewImport: (data, signal) => api.post('/regex-patterns/import/preview', data, { signal, timeout: 60000 }),
  applyImport: (data) => api.post('/regex-patterns/import/apply', data, { timeout: 90000 }),
  getGlobalSettings: () => api.get('/regex-patterns/global-settings'),
  updateGlobalSettings: (settings) => api.put('/regex-patterns/global-settings', settings),
  bulkAddPatterns: (data) => api.post('/regex-patterns/bulk', data),
  bulkDeletePatterns: (data) => api.post('/regex-patterns/bulk-delete', data),
  deleteSelectedPatterns: (data) => api.post('/regex-patterns/delete-selected', data),
  getCommonPatterns: (data) => api.post('/regex-patterns/common', data),
  bulkEditPattern: (data) => api.post('/regex-patterns/bulk-edit', data),
  massEditPreview: (data) => api.post('/regex-patterns/mass-edit-preview', data),
  massEdit: (data) => api.post('/regex-patterns/mass-edit', data),
  updateMatchSettings: (channelId, settings) => api.post(`/channels/${channelId}/match-settings`, settings),
  updateGroupMatchSettings: (groupId, settings) => api.post(`/channels/groups/${groupId}/match-settings`, settings),
  testMatchLive: (data) => api.post('/test-match-live', data),
  bulkMatchCounts: (data) => api.post('/regex-match-counts', data),
  updateBulkMatchSettings: (data) => api.post('/regex-patterns/bulk-settings', data),
};

export const streamAPI = {
  discoverStreams: () => api.post('/discover-streams'),
  refreshPlaylist: (accountId) => api.post('/refresh-playlist', accountId ? { account_id: accountId } : {}),
};

export const m3uAPI = {
  getAccounts: (options) => api.get('/m3u-accounts', options),
  updateAccountPriority: (accountId, data) => api.patch(`/m3u-accounts/${accountId}/priority`, data),
  updateGlobalPriorityMode: (data) => api.put('/m3u-priority/global-mode', data),
};

export const streamCheckerAPI = {
  getStatus: (options) => api.get('/stream-checker/status', options),
  start: () => api.post('/stream-checker/start'),
  stop: () => api.post('/stream-checker/stop'),
  getQueue: () => api.get('/stream-checker/queue'),
  addToQueue: (data) => api.post('/stream-checker/queue/add', data),
  clearQueue: () => api.post('/stream-checker/queue/clear'),
  getConfig: (options) => api.get('/stream-checker/config', options),
  getHardwareStatus: (options) => api.get('/stream-checker/hardware-status', options),
  updateConfig: (config) => api.put('/stream-checker/config', config),
  getProgress: (options) => api.get('/stream-checker/progress', options),
  checkChannel: (channelId) => api.post('/stream-checker/check-channel', { channel_id: channelId }),
  // A single-channel check may refresh providers and probe many streams before
  // replying. Keep the request open while the backend owns the check.
  checkSingleChannel: (channelId, profileId = null, forceCheck = true) => api.post('/stream-checker/check-single-channel', {
    channel_id: channelId,
    ...(profileId ? { profile_id: profileId } : {}),
    force_check: forceCheck,
  }, { timeout: 0 }),
  checkStream: (streamIdOrPayload, options = {}, requestConfig = {}) => {
    const payloadProvided = typeof streamIdOrPayload === 'object'
    const payload = payloadProvided
      ? streamIdOrPayload
      : { stream_id: streamIdOrPayload, ...options };
    const effectiveRequestConfig = payloadProvided ? options : requestConfig;
    // Direct checks may wait for provider capacity and run a serial bitrate
    // recheck. Do not let Axios abandon the request while the reserved backend
    // operation is still running and may persist its result.
    return api.post('/stream-checker/check-stream', payload, {
      ...effectiveRequestConfig,
      timeout: 0,
    });
  },
  checkStreamById: (streamId, options = {}, requestConfig = {}) => api.post(
    `/stream-checker/streams/${streamId}/check`,
    options,
    { ...requestConfig, timeout: 0 },
  ),
  getStreamLastQualityStats: (streamId) => api.get(`/stream-checker/streams/${streamId}/last-quality-stats`),
  markUpdated: (data) => api.post('/stream-checker/mark-updated', data),
  queueAllChannels: (options = {}) => api.post('/stream-checker/queue-all', options),
  triggerGlobalAction: () => api.post('/stream-checker/global-action'),
};

export const qualityStatsV2API = {
  getStream: (streamId) => api.get(`/quality-stats/v2/streams/${streamId}`),
  getProvider: (providerId, params = {}) => api.get(`/quality-stats/v2/providers/${providerId}`, { params }),
  bulk: (data) => api.post('/quality-stats/v2/bulk', data),
};

export const shadowBlankMonitorAPI = {
  getConfig: (options) => api.get('/shadow-blank-monitor/config', options),
  updateConfig: (config) => api.put('/shadow-blank-monitor/config', config),
  getStatus: (options) => api.get('/shadow-blank-monitor/status', options),
  start: () => api.post('/shadow-blank-monitor/start'),
  stop: () => api.post('/shadow-blank-monitor/stop'),
  runOnce: () => api.post('/shadow-blank-monitor/run-once'),
  learnOfflineImage: (payload = {}) => api.post('/shadow-blank-monitor/offline-image/learn', payload),
};

export const viewerActivityAPI = {
  getStatus: (options) => api.get('/viewer-activity/status', options),
};

export const teamarrPreflightAPI = {
  getConfig: (options) => api.get('/teamarr-preflight/config', options),
  updateConfig: (config) => api.put('/teamarr-preflight/config', config),
  getStatus: (options) => api.get('/teamarr-preflight/status', options),
  start: () => api.post('/teamarr-preflight/start'),
  stop: () => api.post('/teamarr-preflight/stop'),
  runOnce: () => api.post('/teamarr-preflight/run-once'),
  forceEventCheck: (identity) => api.post('/teamarr-preflight/events/force-check', { identity }),
  getInspection: (id, options) => api.get(`/teamarr-preflight/inspections/${encodeURIComponent(id)}`, options),
};

export const changelogAPI = {
  compare: (params = {}, { signal } = {}) => api.get('/changelog/compare', { params, signal }),
  getChangelog: (days = 7, page = 1, limit = 10, filters = {}, signal) =>
    api.get('/changelog', { params: { days, page, limit, ...filters }, signal }),
  exportRun: (runId, options = {}) => api.get(`/changelog/${runId}/export`, {
    params: {
      format: options.format || 'json',
      include_url: options.include_url === true ? 'true' : 'false',
      scope: options.scope || 'all',
    },
    responseType: 'blob',
  }),
};

export const deadStreamsAPI = {
  /**
   * Fetch dead streams with SQL-native pagination, sorting, and optional search.
   *
   * @param {Object} [options]
   * @param {number} [options.page=1]
   * @param {number} [options.per_page=20]
   * @param {string} [options.sort_by='marked_dead_at'] - 'marked_dead_at', 'stream_name', 'url', 'reason'
   * @param {string} [options.sort_dir='desc']          - 'desc' or 'asc'
   * @param {string} [options.search='']               - case-insensitive substring filter
   */
  getDeadStreams: (options = {}) => {
    const {
      page = 1,
      per_page = 20,
      sort_by = 'marked_dead_at',
      sort_dir = 'desc',
      search = '',
    } = options;
    const safePage = typeof page === 'number' ? page : parseInt(page) || 1;
    const safePerPage = typeof per_page === 'number' ? per_page : parseInt(per_page) || 20;
    const params = { page: safePage, per_page: safePerPage, sort_by, sort_dir };
    if (search) params.search = search;
    return api.get('/dead-streams', { params });
  },
  reviveStream: (streamUrl) => api.post('/dead-streams/revive', { stream_url: streamUrl }),
  clearAllDeadStreams: () => api.post('/dead-streams/clear'),
};

export const setupAPI = {
  getStatus: (options) => api.get('/setup-wizard', options),
  ensureConfig: () => api.post('/setup-wizard/ensure-config'),
};

export const dispatcharrAPI = {
  getConfig: (options) => api.get('/dispatcharr/config', options),
  updateConfig: (config) => api.put('/dispatcharr/config', config),
  testConnection: (config) => api.post('/dispatcharr/test-connection', config),
  initializeUDI: () => api.post('/dispatcharr/initialize-udi', {}, { timeout: 120000 }),
  getInitializationStatus: (options) => api.get('/dispatcharr/initialization-status', options),
};

// OpenStream monitoring: the API key Streamflow sends to OpenStream's control plane.
export const openstreamAPI = {
  getConfig: (options) => api.get('/openstream/config', options),
  updateConfig: (config) => api.put('/openstream/config', config),
  testConnection: (config) => api.post('/openstream/test-connection', config),
};

export const sessionSettingsAPI = {
  getSettings: () => api.get('/settings/session'),
  updateSettings: (settings) => api.post('/settings/session', settings),
};

export const schedulingAPI = {
  getConfig: (options) => api.get('/scheduling/config', options),
  updateConfig: (config) => api.put('/scheduling/config', config),
  getEPGGrid: (forceRefresh = false) => api.get('/scheduling/epg/grid', { params: { force_refresh: forceRefresh } }),
  getChannelPrograms: (channelId) => api.get(`/scheduling/epg/channel/${channelId}`),
  getEvents: () => api.get('/scheduling/events'),
  createEvent: (eventData) => api.post('/scheduling/events', eventData),
  deleteEvent: (eventId) => api.delete(`/scheduling/events/${eventId}`),
  getAutoCreateRules: () => api.get('/scheduling/auto-create-rules'),
  createAutoCreateRule: (ruleData) => api.post('/scheduling/auto-create-rules', ruleData),
  updateAutoCreateRule: (ruleId, ruleData) => api.put(`/scheduling/auto-create-rules/${ruleId}`, ruleData),
  deleteAutoCreateRule: (ruleId) => api.delete(`/scheduling/auto-create-rules/${ruleId}`),
  testAutoCreateRule: (testData) => api.post('/scheduling/auto-create-rules/test', testData),
  exportAutoCreateRules: () => api.get('/scheduling/auto-create-rules/export'),
  importAutoCreateRules: (rulesData) => api.post('/scheduling/auto-create-rules/import', rulesData),
};

export const versionAPI = {
  getVersion: () => api.get('/version'),
};

export const environmentAPI = {
  getEnvironment: () => api.get('/environment'),
};

// ── These are imported by ChannelConfiguration.jsx but not captured in repomix.
// ── Definitions inferred from usage patterns in ChannelConfiguration.jsx.
// ── DO NOT REMOVE — removing these causes build errors.

export const channelSettingsAPI = {
  getAllSettings: () => api.get('/channel-settings'),
  getSettings: (channelId) => api.get(`/channel-settings/${channelId}`),
  updateSettings: (channelId, settings) => api.post(`/channel-settings/${channelId}`, settings),
};

export const groupSettingsAPI = {
  getAllSettings: () => api.get('/group-settings'),
  getSettings: (groupId) => api.get(`/group-settings/${groupId}`),
  updateSettings: (groupId, settings) => api.post(`/group-settings/${groupId}`, settings),
  bulkDisableMatching: () => api.post('/group-settings/bulk-disable-matching'),
  bulkDisableChecking: () => api.post('/group-settings/bulk-disable-checking'),
};

export const playbackStabilityAPI = {
  getConfig: (options) => api.get('/playback-stability/config', options),
  updateConfig: (config) => api.put('/playback-stability/config', config),
  getStatus: (options) => api.get('/playback-stability/status', options),
  getHistory: (view, options) => api.post('/playback-stability/history', view, options),
};

export const profileAPI = {
  getConfig: (options) => api.get('/profile-config', options),
  getProfileChannels: (profileId, includeSnapshot = false) =>
    api.get(`/channels/profiles/${profileId}`, { params: { include_snapshot: includeSnapshot } }),
};
