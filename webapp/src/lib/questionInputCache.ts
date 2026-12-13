import type { HarnessQuestionRequest } from '@opencuria/chat-core/harness'
import type { QuestionDraft } from '@opencuria/chat-core/harnessQuestion'
import {
  STORED_FAMILIES,
  readStored,
  removeStored,
  removeStoredFamily,
  storedFamilyKey,
  writeStored,
} from '@/lib/browserStorage'

const CACHE = STORED_FAMILIES.questionInput

interface Identity {
  userId: string | number | null | undefined
  organizationId: string | null | undefined
}
type RequestScope = Pick<HarnessQuestionRequest, 'workspace_id' | 'session_id'>
type RequestId = RequestScope & Pick<HarnessQuestionRequest, 'request_id'>

function scopePrefix(identity: Identity, request: RequestScope): string {
  if (!identity.userId || !identity.organizationId || !request.workspace_id || !request.session_id)
    return ''
  return `${JSON.stringify([
    String(identity.userId),
    identity.organizationId,
    request.workspace_id,
    request.session_id,
  ])}:`
}

/** Key of a question's draft within its storage family; empty unless the request is fully scoped. */
export function questionInputCacheKey(identity: Identity, request: RequestId): string {
  const prefix = scopePrefix(identity, request)
  return prefix && request.request_id ? `${prefix}${encodeURIComponent(request.request_id)}` : ''
}

/** The stored draft when it has one string answer and custom text per question. */
function parseDraft(raw: string, questionCount: number): QuestionDraft | null {
  const draft: unknown = JSON.parse(raw)
  if (!draft || typeof draft !== 'object' || !('answers' in draft) || !('custom' in draft))
    return null
  const valid = (value: unknown): value is string[] =>
    Array.isArray(value) &&
    value.length === questionCount &&
    value.every((answer) => typeof answer === 'string')
  return valid(draft.answers) && valid(draft.custom)
    ? { answers: draft.answers, custom: draft.custom }
    : null
}

/** Load a question draft from this tab, ignoring corrupt or unavailable storage. */
export function loadQuestionInputCache(key: string, questionCount: number): QuestionDraft | null {
  if (!key || typeof window === 'undefined') return null
  const stored = storedFamilyKey(CACHE, key)
  try {
    const raw = readStored(stored)
    if (!raw) return null
    const draft = parseDraft(raw, questionCount)
    if (draft) return draft
    removeStored(stored)
  } catch {
    // Storage can be disabled or contain an invalid draft; keep the form usable.
  }
  return null
}

/** Save on each edit, rather than waiting for unmount or a debounced watcher. */
export function saveQuestionInputCache(key: string, draft: QuestionDraft): void {
  if (!key || typeof window === 'undefined') return
  try {
    if ([...draft.answers, ...draft.custom].some((value) => value.length > 0))
      writeStored(storedFamilyKey(CACHE, key), JSON.stringify(draft))
    else removeStored(storedFamilyKey(CACHE, key))
  } catch {
    // Quota/private-mode failures must not interrupt editing or submission.
  }
}

function removeCaches(matches: (key: string) => boolean): void {
  if (typeof window === 'undefined') return
  try {
    removeStoredFamily(CACHE, matches)
  } catch {
    // Storage may be unavailable; the form and authentication must still work.
  }
}

export function clearQuestionInputCache(identity: Identity, request: RequestId): void {
  const key = questionInputCacheKey(identity, request)
  if (key) removeCaches((candidate) => candidate === key)
}

/** Only an authoritative session snapshot may discard drafts for absent requests. */
export function pruneQuestionInputCaches(
  identity: Identity,
  session: RequestScope,
  pendingRequestIds: string[],
): void {
  const prefix = scopePrefix(identity, session)
  if (!prefix) return
  const pending = new Set(pendingRequestIds.map(encodeURIComponent))
  removeCaches((key) => key.startsWith(prefix) && !pending.has(key.slice(prefix.length)))
}

export function clearQuestionInputCaches(): void {
  removeCaches(() => true)
}
