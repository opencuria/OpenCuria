import {
  STORED,
  STORED_FAMILIES,
  readStored,
  removeStored,
  removeStoredFamily,
  storedFamilyKey,
  writeStored,
} from '@/lib/browserStorage'
import { createSecureUuid } from './secureUuid'
import { isRecord } from '@opencuria/chat-core/records'

/** @internal Exported for its tests. */
export const WORKSPACE_DRAFT_TTL_MS = 60 * 60 * 1000
const DRAFTS = STORED_FAMILIES.workspaceDraft

export interface WorkspaceDraftFields {
  mode: 'create' | 'edit'
  name: string
  credentialIds: string[]
  pluginIds: string[]
  workspaceId?: string
  repos?: string[]
  runnerId?: string
  qemuVcpus?: number
  qemuMemoryMb?: number
  qemuDiskSizeGb?: number
  desktopWidth?: number
  desktopHeight?: number
  imageValue?: string
}

export interface WorkspaceDraft {
  version: 1
  id: string
  userId: string
  organizationId: string
  createdAt: number
  returnPath: '/' | '/workspaces' | `/workspaces/${string}`
  fields: WorkspaceDraftFields
}

export type DraftReadResult =
  | { status: 'ok'; draft: WorkspaceDraft }
  | { status: 'missing' | 'invalid' | 'expired' | 'identity-mismatch' | 'storage-error' }

/** A validator of one stored value. */
type Check = (value: unknown) => boolean
/** One validator per property of `T`; no other property is accepted. */
type Checks<T> = Record<keyof T, Check>

function optional(check: Check): Check {
  return (value) => value === undefined || check(value)
}

function isString(value: unknown): value is string {
  return typeof value === 'string'
}

function isStringArray(value: unknown): value is string[] {
  return (
    Array.isArray(value) &&
    value.length <= 1000 &&
    value.every((entry) => typeof entry === 'string' && entry.length <= 512)
  )
}

function isUniqueStringArray(value: unknown): value is string[] {
  return isStringArray(value) && new Set(value).size === value.length
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

/** A finite number within `[min, max]`, even when `even` is set. */
function numberIn(min: number, max: number, even = false): Check {
  return (value) =>
    isFiniteNumber(value) && value >= min && value <= max && (!even || value % 2 === 0)
}

function isSafeReturnPath(value: unknown): value is WorkspaceDraft['returnPath'] {
  return (
    value === '/' ||
    value === '/workspaces' ||
    (typeof value === 'string' && /^\/workspaces\/[\w-]+$/.test(value))
  )
}

const FIELD_CHECKS: Checks<WorkspaceDraftFields> = {
  mode: (value) => value === 'create' || value === 'edit',
  name: (value) => isString(value) && value.length <= 255,
  credentialIds: isUniqueStringArray,
  pluginIds: isUniqueStringArray,
  workspaceId: optional(isString),
  repos: optional((value) => isStringArray(value) && value.length <= 100),
  runnerId: optional(isString),
  qemuVcpus: optional(numberIn(1, 256)),
  qemuMemoryMb: optional(numberIn(512, 1_048_576)),
  qemuDiskSizeGb: optional(numberIn(10, 10_000)),
  desktopWidth: optional(numberIn(800, 3840, true)),
  desktopHeight: optional(numberIn(600, 2160, true)),
  imageValue: optional(
    (value) =>
      isString(value) && value.length <= 300 && /^(captured|definition):[\w-]+$/.test(value),
  ),
}

const DRAFT_CHECKS: Checks<WorkspaceDraft> = {
  version: (value) => value === 1,
  id: isString,
  userId: isString,
  organizationId: isString,
  createdAt: isFiniteNumber,
  returnPath: isSafeReturnPath,
  fields: isWorkspaceDraftFields,
}

/** `value` has only the properties of `checks`, and each passes its check. */
function passes<T>(value: unknown, checks: Checks<T>): value is T {
  const table: Record<string, Check> = checks
  const known = new Set(Object.keys(table))
  return (
    isRecord(value) &&
    Object.keys(value).every((key) => known.has(key)) &&
    Object.entries(table).every(([key, check]) => check(value[key]))
  )
}

function isWorkspaceDraftFields(value: unknown): value is WorkspaceDraftFields {
  // An edit draft names the workspace it edits.
  return passes(value, FIELD_CHECKS) && (value.mode !== 'edit' || Boolean(value.workspaceId))
}

/** An edit draft returns to the workspace it edits. */
function returnsToEditedWorkspace(fields: WorkspaceDraftFields, returnPath: string): boolean {
  return fields.mode !== 'edit' || returnPath === `/workspaces/${fields.workspaceId ?? ''}`
}

function isDraft(value: unknown): value is WorkspaceDraft {
  return passes(value, DRAFT_CHECKS) && returnsToEditedWorkspace(value.fields, value.returnPath)
}

const UNSUPPORTED_RETURN_PATH = 'Workspace return route is not supported.'

/** Why `fields` cannot be saved for `identity` and `returnPath`, or null when they can. */
function draftInputError(
  fields: WorkspaceDraftFields,
  identity: { userId: string | number; organizationId: string },
  returnPath: string,
): string | null {
  if (!isWorkspaceDraftFields(fields))
    return 'Workspace draft contains invalid configuration fields.'
  if (!isSafeReturnPath(returnPath) || !returnsToEditedWorkspace(fields, returnPath)) {
    return UNSUPPORTED_RETURN_PATH
  }
  if (!String(identity.userId).trim() || !identity.organizationId) {
    return 'Sign in and choose an organization before saving a workspace draft.'
  }
  return null
}

/** Store `draft` as the active one; on failure nothing of it stays behind. */
function storeDraft(draft: WorkspaceDraft): boolean {
  try {
    writeStored(storedFamilyKey(DRAFTS, draft.id), JSON.stringify(draft))
    writeStored(STORED.activeWorkspaceDraft, draft.id)
    return true
  } catch {
    removeWorkspaceDraft(draft.id)
    return false
  }
}

/** Persist only validated configuration metadata (never credential values or OAuth tokens). */
export function saveWorkspaceDraft(
  fields: WorkspaceDraftFields,
  identity: { userId: string | number; organizationId: string },
  returnPath: string,
): { id: string; error?: string } {
  const error = draftInputError(fields, identity, returnPath)
  // The second test only narrows: draftInputError already rejected unsafe paths.
  if (error !== null || !isSafeReturnPath(returnPath)) {
    return { id: '', error: error ?? UNSUPPORTED_RETURN_PATH }
  }
  const id = createSecureUuid()
  if (!id) return { id: '', error: 'Secure workspace draft IDs are unavailable in this browser.' }
  const draft: WorkspaceDraft = {
    version: 1,
    id,
    userId: String(identity.userId),
    organizationId: identity.organizationId,
    createdAt: Date.now(),
    returnPath,
    fields: {
      ...fields,
      credentialIds: [...fields.credentialIds],
      pluginIds: [...fields.pluginIds],
      ...(fields.repos ? { repos: [...fields.repos] } : {}),
    },
  }
  if (storeDraft(draft)) return { id }
  return {
    id: '',
    error:
      'Workspace draft could not be saved in this browser session. Please keep this dialog open and try again.',
  }
}

/** The stored draft `id` parsed, or why there is none to use. */
function loadDraft(id: string): DraftReadResult {
  let raw: string | null
  try {
    raw = readStored(storedFamilyKey(DRAFTS, id))
  } catch {
    return { status: 'storage-error' }
  }
  if (!raw) return { status: 'missing' }
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return { status: 'invalid' }
  }
  return isDraft(parsed) && parsed.id === id
    ? { status: 'ok', draft: parsed }
    : { status: 'invalid' }
}

/** Why `draft` may no longer be used by `identity`, or null when it may. */
function staleDraftStatus(
  draft: WorkspaceDraft,
  identity: {
    userId: string | number | null | undefined
    organizationId: string | null | undefined
  },
): 'expired' | 'identity-mismatch' | null {
  const now = Date.now()
  if (now - draft.createdAt > WORKSPACE_DRAFT_TTL_MS || draft.createdAt > now) return 'expired'
  if (
    String(identity.userId ?? '') !== draft.userId ||
    identity.organizationId !== draft.organizationId
  ) {
    return 'identity-mismatch'
  }
  return null
}

export function readWorkspaceDraft(
  id: string | null | undefined,
  identity: {
    userId: string | number | null | undefined
    organizationId: string | null | undefined
  },
): DraftReadResult {
  if (!id) return { status: 'missing' }
  const loaded = loadDraft(id)
  if (loaded.status === 'ok') {
    const stale = staleDraftStatus(loaded.draft, identity)
    if (!stale) return loaded
    removeWorkspaceDraft(id)
    return { status: stale }
  }
  if (loaded.status === 'invalid') removeWorkspaceDraft(id)
  return loaded
}

export function getActiveWorkspaceDraftId(): string | null {
  try {
    return readStored(STORED.activeWorkspaceDraft)
  } catch {
    return null
  }
}

export function clearWorkspaceDrafts(): void {
  try {
    removeStoredFamily(DRAFTS)
    removeStored(STORED.activeWorkspaceDraft)
  } catch {
    // Storage may be unavailable; there is nothing else to clear.
  }
}

export function removeWorkspaceDraft(id: string): void {
  try {
    removeStored(storedFamilyKey(DRAFTS, id))
    if (readStored(STORED.activeWorkspaceDraft) === id) removeStored(STORED.activeWorkspaceDraft)
  } catch {
    // Best-effort cleanup; draft data remains metadata-only.
  }
}
