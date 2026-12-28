import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useHarnessStore } from '@/stores/harness'
import { useAuthStore } from '@/stores/auth'
import { listHarnessParts, resolveHarnessQuestion } from '@/services/harness.api'
import {
  loadQuestionInputCache,
  questionInputCacheKey,
  saveQuestionInputCache,
} from '@/lib/questionInputCache'
import type {
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessSession,
} from '@opencuria/chat-core/harness'
import { emptyTimeline } from '@/stores/harness.fixtures'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

vi.mock('@/services/harness.api', async () =>
  (await import('@/stores/harness.fixtures')).harnessApiModule({
    resolveHarnessQuestion: vi.fn().mockResolvedValue({ request_id: 'q-1', status: 'answered' }),
  }),
)

const listPartsMock = vi.mocked(listHarnessParts)
const resolveQuestionMock = vi.mocked(resolveHarnessQuestion)
const draft = { answers: ['blue'], custom: ['manual'] }
const user = {
  id: 17,
  email: 'user@example.com',
  first_name: 'Test',
  last_name: 'User',
  is_instance_admin: false,
  has_password: true,
}

function questionKey(overrides: Partial<HarnessQuestionRequest> = {}): string {
  return questionInputCacheKey(
    { userId: user.id, organizationId: 'org-1' },
    { ...makeQuestion(), ...overrides },
  )
}

function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return buildHarnessSession({
    workspace_id: 'ws-1',
    title: 'Chat',
    model: 'acme/think',
    reasoning_effort: 'high',
    status: 'busy',
    ...overrides,
  })
}

function makePermission(
  overrides: Partial<HarnessPermissionRequest> = {},
): HarnessPermissionRequest {
  return {
    request_id: 'perm-1',
    session_id: 'session-1',
    workspace_id: 'ws-1',
    tool: 'bash',
    pattern: 'reboot',
    title: '$ reboot',
    status: 'pending',
    ...overrides,
  }
}

function makeQuestion(overrides: Partial<HarnessQuestionRequest> = {}): HarnessQuestionRequest {
  return {
    request_id: 'q-1',
    session_id: 'session-1',
    workspace_id: 'ws-1',
    questions: [{ question: 'Which color?' }],
    status: 'pending',
    ...overrides,
  }
}

describe('harness store pending gate hydration', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    listPartsMock.mockResolvedValue({ ...emptyTimeline, session: makeSession(), messages: [] })
    resolveQuestionMock.mockResolvedValue({ request_id: 'q-1', status: 'answered', resumed: true })
  })

  it('hydrates pending permissions and questions from fetchParts', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession()]
    store.setActiveSession('session-1')
    listPartsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession(),
      messages: [],
      permissions: [makePermission()],
      questions: [makeQuestion()],
    })

    await store.fetchParts('session-1', false)

    expect(store.activePermissionRequests.map((row) => row.request_id)).toEqual(['perm-1'])
    expect(store.activeQuestionRequests.map((row) => row.request_id)).toEqual(['q-1'])
  })

  it('replaces stale pending gates for the fetched session only', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession()]
    store.setActiveSession('session-1')
    store.handlePermissionRequired(makePermission({ request_id: 'stale-perm' }))
    store.handleQuestionRequired(makeQuestion({ request_id: 'stale-q' }))
    store.handlePermissionRequired(
      makePermission({ request_id: 'other-perm', session_id: 'session-2' }),
    )
    listPartsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession(),
      messages: [],
      permissions: [makePermission()],
      questions: [makeQuestion()],
    })

    await store.fetchParts('session-1', false)

    expect(store.pendingPermissions['stale-perm']).toBeUndefined()
    expect(store.pendingQuestions['stale-q']).toBeUndefined()
    expect(store.pendingPermissions['perm-1']?.title).toBe('$ reboot')
    expect(store.pendingQuestions['q-1']?.questions[0]?.question).toBe('Which color?')
    expect(store.pendingPermissions['other-perm']?.session_id).toBe('session-2')
  })

  it('leaves gates settled that the server listed before their answer', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession()]
    store.setActiveSession('session-1')
    store.handlePermissionRequired(makePermission({ title: 'Before' }))
    store.handleQuestionRequired(makeQuestion())
    store.handlePermissionRequired(makePermission({ request_id: 'open-perm', title: 'Before' }))
    listPartsMock.mockImplementationOnce(() => {
      const listed = {
        ...{ ...emptyTimeline, session: makeSession(), messages: [] },
        permissions: [makePermission(), makePermission({ request_id: 'open-perm' })],
        questions: [makeQuestion(), makeQuestion({ request_id: 'new-q' })],
      }
      store.handlePermissionResolved('perm-1', 'once')
      store.handleQuestionResolved('q-1', 'answered')
      return Promise.resolve(listed)
    })

    await store.fetchParts('session-1', false)

    expect(store.activePermissionRequests).toMatchObject([
      { request_id: 'open-perm', title: '$ reboot', status: 'pending' },
    ])
    expect(store.activeQuestionRequests.map((row) => row.request_id)).toEqual(['new-q'])
  })

  it('leaves gates settled that came and went while a load was on its way', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession()]
    store.setActiveSession('session-1')
    listPartsMock.mockImplementationOnce(async () => {
      const listed = {
        ...{ ...emptyTimeline, session: makeSession(), messages: [] },
        permissions: [makePermission(), makePermission({ request_id: 'perm-unseen' })],
        questions: [makeQuestion(), makeQuestion({ request_id: 'q-answered' })],
      }
      store.handlePermissionRequired(makePermission())
      store.handleQuestionRequired(makeQuestion())
      store.handleQuestionRequired(makeQuestion({ request_id: 'q-answered' }))
      store.handlePermissionResolved('perm-1', 'once')
      store.handlePermissionResolved('perm-unseen', 'once')
      store.handleQuestionResolved('q-1', 'answered')
      await store.resolveQuestion('session-1', 'q-answered', ['blue'])
      return listed
    })

    await store.fetchParts('session-1', false)

    expect(store.activePermissionRequests).toEqual([])
    expect(store.activeQuestionRequests).toEqual([])
  })

  it('settles descendant gates the parent timeline no longer lists', async () => {
    const auth = useAuthStore()
    auth.user = user
    auth.activeOrganizationId = 'org-1'
    const store = useHarnessStore()
    store.sessions = [
      makeSession({ status: 'idle' }),
      makeSession({ id: 'child-1', parent_id: 'session-1', status: 'idle' }),
      makeSession({ id: 'session-2', parent_id: null }),
    ]
    store.setActiveSession('session-1')
    store.handlePermissionRequired(
      makePermission({ request_id: 'child-perm', session_id: 'child-1' }),
    )
    store.handleQuestionRequired(makeQuestion({ request_id: 'child-q', session_id: 'child-1' }))
    store.handlePermissionRequired(
      makePermission({ request_id: 'other-perm', session_id: 'session-2' }),
    )
    const childDraftKey = questionKey({ request_id: 'child-q', session_id: 'child-1' })
    saveQuestionInputCache(childDraftKey, draft)
    // Stopped elsewhere while the socket was down: the root's authoritative
    // timeline (which covers descendants) no longer lists the subagent gates.
    listPartsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession({ status: 'idle' }),
      messages: [],
      permissions: [],
      questions: [],
    })

    await store.fetchParts('session-1')

    expect(store.activePermissionRequests).toEqual([])
    expect(store.activeQuestionRequests).toEqual([])
    expect(loadQuestionInputCache(childDraftKey, 1)).toBeNull()
    expect(store.pendingPermissions['other-perm']?.session_id).toBe('session-2')
  })

  it('surfaces descendant permission and question gates on the parent session', () => {
    const store = useHarnessStore()
    store.sessions = [
      makeSession(),
      makeSession({
        id: 'child-1',
        parent_id: 'session-1',
        agent_name: 'explore',
        title: 'Explore backend',
      }),
      makeSession({ id: 'session-2', parent_id: null, title: 'Other' }),
    ]
    store.setActiveSession('session-1')
    store.handlePermissionRequired(
      makePermission({
        request_id: 'child-perm',
        session_id: 'child-1',
        agent_name: 'explore',
      }),
    )
    store.handleQuestionRequired(
      makeQuestion({ request_id: 'child-q', session_id: 'child-1', agent_name: 'explore' }),
    )
    store.handlePermissionRequired(
      makePermission({ request_id: 'sibling-perm', session_id: 'session-2' }),
    )

    expect(store.activePermissionRequests.map((row) => row.request_id)).toEqual(['child-perm'])
    expect(store.activePermissionRequests[0]?.agent_name).toBe('explore')
    expect(store.activeQuestionRequests.map((row) => row.request_id)).toEqual(['child-q'])
    expect(store.activeQuestionRequests[0]?.agent_name).toBe('explore')
  })

  it.each([
    ['submit', false, ['blue']],
    ['skip', true, []],
  ])('clears a draft after successful question %s', async (_action, reject, answers) => {
    const auth = useAuthStore()
    auth.user = user
    auth.activeOrganizationId = 'org-1'
    const store = useHarnessStore()
    const question = makeQuestion()
    const cacheKey = questionKey()
    store.handleQuestionRequired(question)
    saveQuestionInputCache(cacheKey, draft)

    await store.resolveQuestion('session-1', 'q-1', answers, reject)

    expect(resolveQuestionMock).toHaveBeenCalledWith('session-1', 'q-1', { answers, reject })
    expect(loadQuestionInputCache(cacheKey, 1)).toBeNull()
    expect(store.pendingQuestions['q-1']).toBeUndefined()
  })

  it('keeps a draft when question resolution fails', async () => {
    const auth = useAuthStore()
    auth.user = user
    auth.activeOrganizationId = 'org-1'
    const store = useHarnessStore()
    store.handleQuestionRequired(makeQuestion())
    const cacheKey = questionKey()
    saveQuestionInputCache(cacheKey, draft)
    resolveQuestionMock.mockRejectedValueOnce(new Error('network error'))

    await store.resolveQuestion('session-1', 'q-1', ['blue'])

    expect(loadQuestionInputCache(cacheKey, 1)).toEqual(draft)
    expect(store.pendingQuestions['q-1']?.status).toBe('pending')
  })

  it('prunes persisted drafts from an authoritative parts response after reload', async () => {
    const auth = useAuthStore()
    auth.user = user
    auth.activeOrganizationId = 'org-1'
    const store = useHarnessStore()
    const pendingKey = questionKey({ request_id: 'pending' })
    const staleKey = questionKey({ request_id: 'stale' })
    const otherSessionKey = questionInputCacheKey(
      { userId: user.id, organizationId: 'org-1' },
      { workspace_id: 'ws-1', session_id: 'session-2', request_id: 'other-session' },
    )
    for (const cacheKey of [pendingKey, staleKey, otherSessionKey]) {
      saveQuestionInputCache(cacheKey, draft)
    }
    listPartsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession(),
      messages: [],
      questions: [makeQuestion({ request_id: 'pending' })],
    })

    await store.fetchParts('session-1', false)

    expect(loadQuestionInputCache(pendingKey, 1)).toEqual(draft)
    expect(loadQuestionInputCache(staleKey, 1)).toBeNull()
    expect(loadQuestionInputCache(otherSessionKey, 1)).toEqual(draft)
  })
})

describe('question cache async navigation', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    const auth = useAuthStore()
    auth.user = user
    auth.activeOrganizationId = 'org-1'
  })

  it.each(['organization', 'user', 'workspace'])(
    'clears the original draft when %s changes during submit',
    async (change) => {
      const auth = useAuthStore()
      const store = useHarnessStore()
      const request = makeQuestion()
      store.handleQuestionRequired(request)
      const originalKey = questionKey()
      saveQuestionInputCache(originalKey, draft)
      let finish!: (outcome: { request_id: string; status: string; resumed: boolean }) => void
      resolveQuestionMock.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = resolve
          }),
      )
      const flight = store.resolveQuestion(request.session_id, request.request_id, ['blue'])
      store.reset()
      if (change === 'organization') auth.activeOrganizationId = 'org-2'
      else if (change === 'user') auth.user = { ...user, id: user.id + 1 }
      const other =
        change === 'workspace'
          ? makeQuestion({ workspace_id: 'ws-2', session_id: 'session-2' })
          : makeQuestion()
      const otherKey = questionInputCacheKey(
        { userId: auth.user?.id, organizationId: auth.activeOrganizationId },
        other,
      )
      store.handleQuestionRequired(other)
      saveQuestionInputCache(otherKey, draft)
      finish({ request_id: request.request_id, status: 'answered', resumed: true })
      await flight

      expect(loadQuestionInputCache(originalKey, 1)).toBeNull()
      expect(loadQuestionInputCache(otherKey, 1)).toEqual(draft)
      expect(store.pendingQuestions[other.request_id]).toBeDefined()
    },
  )
})
