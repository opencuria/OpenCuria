/** Shared chat API bindings and web settings endpoints. */

import { createHarnessApi } from '@opencuria/client/harness'
import { createAgentSettingsApi, createProviderAccountsApi } from '@opencuria/client/settings'
import { getApiClient } from './api'

export const {
  listConversations: listHarnessConversations,
  listSessions: listHarnessSessions,
  createSession: createHarnessSession,
  send: sendHarnessMessage,
  timeline: listHarnessParts,
  getPart: getHarnessPart,
  listTodos: listHarnessTodos,
  abort: abortHarnessSession,
  edit: editHarnessMessage,
  fork: forkHarnessSession,
  patchSession: patchHarnessSession,
  deleteSession: deleteHarnessSession,
  markRead: markHarnessSessionRead,
  markUnread: markHarnessSessionUnread,
  steer: steerHarnessSession,
  withdraw: withdrawHarnessSteer,
  scheduleMessage: scheduleHarnessMessage,
  rescheduleMessage: rescheduleHarnessMessage,
  withdrawScheduledMessage: withdrawHarnessScheduledMessage,
  sendScheduledMessage: sendHarnessScheduledMessage,
  dismissNotice: dismissHarnessNotice,
  resolvePermission: resolveHarnessPermission,
  resolveQuestion: resolveHarnessQuestion,
  setMode: setSessionMode,
  listEngineModels,
  listAgentConfigs,
  saveAgentConfigs,
  listRecentModels,
  saveRecentModel,
  getDefaultConfig: getProviderConfig,
  saveDefaultConfig: saveProviderConfig,
} = createHarnessApi(() => getApiClient())

/** Shared model-catalog and engine-availability refresh signal. */
export const HARNESS_ENGINE_CONNECTION_CHANGED_EVENT = 'harness:engine-connection-changed'

const { listEngines } = createHarnessApi(() => getApiClient())
let enginesRequest: ReturnType<typeof listEngines> | null = null

/** The engines and their connection state; callers that ask meanwhile share the request. */
export function listHarnessEngines(): ReturnType<typeof listEngines> {
  if (enginesRequest) return enginesRequest
  const request = listEngines().finally(() => {
    if (enginesRequest === request) enginesRequest = null
  })
  enginesRequest = request
  return request
}

if (typeof window !== 'undefined') {
  // A request from before the change may still answer the old state.
  window.addEventListener(HARNESS_ENGINE_CONNECTION_CHANGED_EVENT, () => {
    enginesRequest = null
  })
}

/** Notify mounted chat surfaces after an account or selection mutation. */
export function notifyProviderAccountsChanged(): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new Event(HARNESS_ENGINE_CONNECTION_CHANGED_EVENT))
}

export const {
  list: listProviderAccounts,
  create: createProviderAccount,
  update: updateProviderAccount,
  delete: deleteProviderAccount,
  select: selectProviderAccount,
  startChatGptOAuth,
  chatGptOAuthStatus: getChatGptOAuthStatus,
  cancelChatGptOAuth,
} = createProviderAccountsApi(getApiClient)

export const {
  getSubagentConfig,
  saveSubagentConfig,
  getComputerUseConfig,
  saveComputerUseConfig,
} = createAgentSettingsApi(getApiClient)
