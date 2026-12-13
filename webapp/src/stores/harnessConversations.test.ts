import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STORED, writeStored, removeStored } from '@/lib/browserStorage'
import { createPinia, setActivePinia } from 'pinia'

import { useHarnessConversationStore } from '@/stores/harnessConversations'
import {
  listHarnessConversations,
  markHarnessSessionRead,
  markHarnessSessionUnread,
} from '@/services/harness.api'
import type { HarnessConversation } from '@opencuria/chat-core/harness'
import { present } from '@/components/queries.fixtures'

vi.mock('@/services/harness.api', () => ({
  listHarnessConversations: vi.fn().mockResolvedValue([]),
  markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
  markHarnessSessionUnread: vi.fn().mockResolvedValue(undefined),
}))

const markReadMock = vi.mocked(markHarnessSessionRead)
const markUnreadMock = vi.mocked(markHarnessSessionUnread)
const listMock = vi.mocked(listHarnessConversations)

function makeConversation(overrides: Partial<HarnessConversation> = {}): HarnessConversation {
  return {
    harness_id: 'native',
    manual_unread: false,
    needs_attention: false,
    attention_kind: '',
    session_id: 'session-1',
    workspace_id: 'ws-1',
    workspace_name: 'Workspace One',
    title: 'Fix tests',
    status: 'busy',
    mode: 'build',
    agent_name: 'build',
    model: 'acme/think',
    reasoning_effort: 'high',
    unread: false,
    updated_at: '2026-03-29T10:00:00.000Z',
    last_message_at: '2026-03-29T10:00:00.000Z',
    ...overrides,
  }
}

describe('harnessConversations store unread', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    setActivePinia(createPinia())
    vi.clearAllMocks()
    removeStored(STORED.activeOrganization)
  })

  afterEach(() => {
    removeStored(STORED.activeOrganization)
    vi.clearAllTimers()
    vi.useRealTimers()
  })

  it('marks idle as unread when the session is not being viewed', () => {
    const store = useHarnessConversationStore()
    store.conversations = [makeConversation()]
    store.updateSessionStatus('session-1', 'idle', false)
    expect(store.conversations[0]?.unread).toBe(true)
    expect(store.conversations[0]?.status).toBe('idle')
  })

  it('does not persist duplicate reads when already read and coalesces an in-flight mark-read', async () => {
    const store = useHarnessConversationStore()
    store.conversations = [makeConversation({ status: 'idle', unread: false })]
    await store.markAsRead('session-1')
    expect(markReadMock).not.toHaveBeenCalled()

    present(store.conversations[0]).unread = true
    let resolve!: () => void
    markReadMock.mockImplementationOnce(
      () =>
        new Promise<void>((r) => {
          resolve = r
        }),
    )
    const first = store.markAsRead('session-1')
    const second = store.markAsRead('session-1')
    expect(markReadMock).toHaveBeenCalledTimes(1)
    resolve()
    await Promise.all([first, second])
  })

  it('rolls back mark-unread when the API fails', async () => {
    markUnreadMock.mockRejectedValueOnce(new Error('offline'))
    const store = useHarnessConversationStore()
    store.conversations = [makeConversation({ status: 'idle', unread: false })]
    await store.markAsUnread('session-1')
    expect(store.conversations[0]?.unread).toBe(false)
    expect(store.conversations[0]?.manual_unread).toBe(false)
  })

  it('does not clear manual unread when a session becomes busy', () => {
    const store = useHarnessConversationStore()
    store.conversations = [makeConversation({ status: 'idle', unread: true, manual_unread: true })]
    store.updateSessionStatus('session-1', 'busy')
    expect(store.conversations[0]?.unread).toBe(true)
    expect(store.conversations[0]?.manual_unread).toBe(true)
    expect(store.conversations[0]?.status).toBe('busy')
  })

  it('clears attention immediately then refreshes from the server', async () => {
    listMock.mockResolvedValueOnce([])
    const store = useHarnessConversationStore()
    store.conversations = [
      makeConversation({ needs_attention: true, attention_kind: 'permission' }),
    ]
    store.clearAttention('session-1')
    expect(store.conversations[0]?.needs_attention).toBe(false)
    expect(store.conversations[0]?.attention_kind).toBe('')
    await vi.advanceTimersByTimeAsync(300)
    expect(listMock).toHaveBeenCalled()
  })

  it('does not manufacture timestamps or reorder conversations on status transitions', () => {
    vi.setSystemTime(new Date('2026-03-29T12:00:00.000Z'))
    const store = useHarnessConversationStore()
    store.conversations = [
      makeConversation({
        session_id: 'recent',
        status: 'idle',
        last_message_at: '2026-03-29T11:00:00.000Z',
      }),
      makeConversation({ status: 'idle' }),
    ]
    const originalOrder = store.conversations
    store.updateSessionStatus('session-1', 'busy')
    store.updateSessionStatus('session-1', 'idle')
    expect(store.conversations).toBe(originalOrder)
    expect(store.conversations.map((row) => row.session_id)).toEqual(['recent', 'session-1'])
    expect(store.conversations.map((row) => row.last_message_at)).toEqual([
      '2026-03-29T11:00:00.000Z',
      '2026-03-29T10:00:00.000Z',
    ])
    expect(store.conversations[1]?.status).toBe('idle')
    expect(store.conversations[1]?.unread).toBe(true)
    expect(listMock).not.toHaveBeenCalled()
  })

  it('coalesces status changes and applies authoritative timestamps and order after refresh', async () => {
    const store = useHarnessConversationStore()
    store.conversations = [
      makeConversation({
        session_id: 'recent',
        status: 'idle',
        last_message_at: '2026-03-29T11:00:00.000Z',
      }),
      makeConversation({ status: 'idle' }),
    ]
    listMock.mockResolvedValueOnce([
      makeConversation({
        session_id: 'recent',
        status: 'busy',
        last_message_at: '2026-03-29T11:00:00.000Z',
      }),
      makeConversation({
        status: 'idle',
        unread: true,
        last_message_at: '2026-03-29T11:30:00.000Z',
      }),
    ])
    store.updateSessionStatus('session-1', 'busy')
    await vi.advanceTimersByTimeAsync(200)
    store.updateSessionStatus('recent', 'busy')
    store.updateSessionStatus('session-1', 'idle')
    await vi.advanceTimersByTimeAsync(299)
    expect(listMock).not.toHaveBeenCalled()
    expect(store.conversations.map((row) => row.session_id)).toEqual(['recent', 'session-1'])
    await vi.advanceTimersByTimeAsync(1)
    expect(listMock).toHaveBeenCalledTimes(1)
    expect(store.conversations.map((row) => row.session_id)).toEqual(['session-1', 'recent'])
    expect(store.conversations[0]?.last_message_at).toBe('2026-03-29T11:30:00.000Z')
  })

  it('waits for an older fetch and coalesces invalidations into one fresh fetch', async () => {
    let resolve!: (rows: HarnessConversation[]) => void
    listMock.mockImplementationOnce(
      () =>
        new Promise((r) => {
          resolve = r
        }),
    )
    const authoritative = makeConversation({
      status: 'idle',
      last_message_at: '2026-03-29T11:30:00.000Z',
    })
    listMock.mockResolvedValueOnce([authoritative])
    const store = useHarnessConversationStore()
    store.conversations = [makeConversation()]
    const originalFetch = store.fetchConversations()
    const duplicateFetch = store.fetchConversations()
    store.updateSessionStatus('session-1', 'idle')
    await vi.advanceTimersByTimeAsync(300)
    expect(listMock).toHaveBeenCalledTimes(1)
    expect(store.conversations[0]?.last_message_at).toBe('2026-03-29T10:00:00.000Z')
    store.updateSessionStatus('session-1', 'busy')
    store.updateSessionStatus('session-1', 'idle')
    await vi.advanceTimersByTimeAsync(300)
    expect(listMock).toHaveBeenCalledTimes(1)
    resolve([makeConversation()])
    await Promise.all([originalFetch, duplicateFetch])
    await vi.advanceTimersByTimeAsync(0)
    expect(listMock).toHaveBeenCalledTimes(2)
    expect(store.conversations).toEqual([authoritative])
    await vi.advanceTimersByTimeAsync(1000)
    expect(listMock).toHaveBeenCalledTimes(2)
  })

  it('does not follow up a waiting refresh after the organization changes', async () => {
    writeStored(STORED.activeOrganization, 'org-a')
    let resolve!: (rows: HarnessConversation[]) => void
    listMock.mockImplementationOnce(
      () =>
        new Promise((r) => {
          resolve = r
        }),
    )
    const store = useHarnessConversationStore()
    store.conversations = [makeConversation()]
    const originalFetch = store.fetchConversations()
    store.updateSessionStatus('session-1', 'idle')
    await vi.advanceTimersByTimeAsync(300)
    writeStored(STORED.activeOrganization, 'org-b')
    resolve([makeConversation()])
    await originalFetch
    await vi.advanceTimersByTimeAsync(1000)
    expect(listMock).toHaveBeenCalledTimes(1)
    expect(store.conversations[0]?.status).toBe('idle')
    expect(store.conversations[0]?.last_message_at).toBe('2026-03-29T10:00:00.000Z')
  })

  it('keeps local status, unread state, timestamps and order when refresh fails', async () => {
    const store = useHarnessConversationStore()
    store.conversations = [
      makeConversation({ session_id: 'recent', last_message_at: '2026-03-29T11:00:00.000Z' }),
      makeConversation({ manual_unread: true, unread: true }),
    ]
    listMock.mockRejectedValueOnce(new Error('offline'))
    store.updateSessionStatus('session-1', 'idle', true)
    const localState = store.conversations.map((row) => ({ ...row }))
    await vi.advanceTimersByTimeAsync(300)
    expect(listMock).toHaveBeenCalledTimes(1)
    expect(store.conversations).toEqual(localState)
    expect(store.conversations[1]?.status).toBe('idle')
    expect(store.conversations[1]?.manual_unread).toBe(true)
    expect(store.conversations[1]?.unread).toBe(true)
    expect(store.conversations[1]?.last_message_at).toBe('2026-03-29T10:00:00.000Z')
    expect(store.error).toBe('offline')
    expect(store.loading).toBe(false)
  })

  it('keeps a load error while refreshes fail and clears it once one succeeds', async () => {
    const store = useHarnessConversationStore()
    let fail!: (error: Error) => void
    listMock.mockRejectedValueOnce(new Error('offline')).mockReturnValueOnce(
      new Promise((_resolve, reject) => {
        fail = reject
      }),
    )
    await store.fetchConversations()
    expect(store.error).toBe('offline')
    const retry = store.fetchConversations()
    // A refresh in flight does not hide the error it may not fix.
    expect(store.error).toBe('offline')
    fail(new Error('still offline'))
    await retry
    expect(store.error).toBe('still offline')
    listMock.mockResolvedValueOnce([makeConversation()])
    await store.fetchConversations()
    expect(store.error).toBeNull()
  })

  it('forgets the load error of the previous organization', async () => {
    writeStored(STORED.activeOrganization, 'org-a')
    listMock.mockRejectedValueOnce(new Error('offline'))
    const store = useHarnessConversationStore()
    await store.fetchConversations()
    expect(store.error).toBe('offline')
    writeStored(STORED.activeOrganization, 'org-b')
    listMock.mockReturnValueOnce(new Promise(() => undefined))
    void store.fetchConversations()
    expect(store.error).toBeNull()
  })
})
