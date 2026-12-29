/**
 * Browser storage: the only module that touches `localStorage` and
 * `sessionStorage`. The signed-in session and every persisted UI state go
 * through it, under the keys declared here. Users keep stored values across
 * releases, so a key is never renamed.
 *
 * Reads and writes throw exactly as the browser does (storage disabled, quota
 * exceeded); each caller decides how its feature degrades.
 */

import type { ChatInputStorage } from '@opencuria/chat-core/chatInputCache'

/** `local` outlives the browser session; `session` lives as long as the tab. */
type StorageArea = 'local' | 'session'

/** One stored value. */
export interface StoredKey {
  readonly area: StorageArea
  readonly key: string
}

/** Stored values that share a prefix and differ by a suffix (user, workspace, chat, ...). */
export interface StoredFamily {
  readonly area: StorageArea
  readonly prefix: string
}

function local(key: string): StoredKey {
  return { area: 'local', key }
}

function session(key: string): StoredKey {
  return { area: 'session', key }
}

export const STORED = {
  accessToken: local('opencuria:access-token'),
  refreshToken: local('opencuria:refresh-token'),
  activeOrganization: local('opencuria:active-org'),
  user: local('opencuria:user'),
  organizations: local('opencuria:organizations'),
  /** OAuth `state` of a pending SSO login. */
  ssoState: session('opencuria:sso-state'),
  /** The page a pending SSO login returns to (`loginTarget`). */
  ssoNext: session('opencuria:sso-next'),
  theme: local('opencuria-theme'),
  sidePanelWidth: local('opencuria-side-panel-width'),
  sidePanelState: local('opencuria-side-panel-state'),
  chatSide: local('opencuria-sidebar-chat-side'),
  navigationWidth: local('opencuria-navigation-width'),
  leftChatWidth: local('opencuria-left-chat-width'),
  /** Workspace the chat home view selected last. */
  lastWorkspace: local('opencuria:last-workspace'),
  /** Tree or list view of a commit's changed files. */
  commitFilesView: local('opencuria:git:cdvViewType'),
  commitDetailsHeight: local('opencuria:git:cdvHeight'),
  /** Time zone the schedule calendar shows (`browser` or an IANA zone). */
  scheduleTimeZone: local('opencuria:schedule-time-zone'),
  /** User whose unsent texts this tab keeps over an expired session. */
  tabUser: session('opencuria:tab-user'),
  /** Workspace draft the create dialog resumes after a detour. */
  activeWorkspaceDraft: session('opencuria:workspace-draft-active'),
} as const satisfies Record<string, StoredKey>

export const STORED_FAMILIES = {
  /** Collapsed sidebar workspaces, per user and organization. */
  collapsedWorkspaces: {
    area: 'local',
    prefix: 'opencuria-sidebar-collapsed-workspaces:',
  },
  /** Last selected Git repository, per workspace. */
  gitRepository: { area: 'local', prefix: 'opencuria:git:selectedRepo:' },
  /** Workspace drafts, per draft ID. */
  workspaceDraft: { area: 'session', prefix: 'opencuria:workspace-draft:' },
  /** Unsent answers to agent questions, per user, organization, chat and request. */
  questionInput: { area: 'session', prefix: 'question-input:' },
  /** Unsent composer text, keyed by chat-core's `chatInputCacheKey`. */
  chatInput: { area: 'session', prefix: 'chat-input-' },
  /** Sent messages the server does not have yet (chat-core's `UnsentMessages`), per chat. */
  unsentMessages: { area: 'session', prefix: 'unsent-message-' },
  /** The shell this browser tab has open, per workspace. */
  terminal: { area: 'session', prefix: 'opencuria:terminal:' },
} as const satisfies Record<string, StoredFamily>

/** The value of `family` for `suffix`. */
export function storedFamilyKey(family: StoredFamily, suffix: string): StoredKey {
  return { area: family.area, key: `${family.prefix}${suffix}` }
}

function storageOf(area: StorageArea): Storage {
  return area === 'local' ? localStorage : sessionStorage
}

export function readStored(stored: StoredKey): string | null {
  return storageOf(stored.area).getItem(stored.key)
}

export function writeStored(stored: StoredKey, value: string): void {
  storageOf(stored.area).setItem(stored.key, value)
}

export function removeStored(stored: StoredKey): void {
  storageOf(stored.area).removeItem(stored.key)
}

/** Remove every value of `family` whose suffix `matches`; all of them without a filter. */
export function removeStoredFamily(
  family: StoredFamily,
  matches: (suffix: string) => boolean = () => true,
): void {
  const storage = storageOf(family.area)
  for (let index = storage.length - 1; index >= 0; index -= 1) {
    const key = storage.key(index)
    if (key?.startsWith(family.prefix) && matches(key.slice(family.prefix.length)))
      storage.removeItem(key)
  }
}

/**
 * `family` as the synchronous string storage chat-core expects, e.g. for its
 * composer drafts. A key outside the family is a programming error.
 */
export function familyStorage(family: StoredFamily): ChatInputStorage {
  const stored = (key: string): StoredKey => {
    if (!key.startsWith(family.prefix)) throw new Error(`${key} is not a ${family.prefix} key`)
    return { area: family.area, key }
  }
  return {
    getItem: (key) => readStored(stored(key)),
    setItem: (key, value) => {
      writeStored(stored(key), value)
    },
    removeItem: (key) => {
      removeStored(stored(key))
    },
  }
}
