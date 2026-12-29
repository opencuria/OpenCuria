import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { present } from '@/components/queries.fixtures'
import { useHarnessStore } from '@/stores/harness'
import { useChatGateActions } from './useChatGateActions'

function openChatWithGates() {
  const store = useHarnessStore()
  store.sessions = [buildHarnessSession({ id: 'session-1' })]
  store.setActiveSession('session-1')
  store.pendingPermissions = {
    'perm-1': {
      request_id: 'perm-1',
      session_id: 'session-1',
      workspace_id: 'ws-1',
      tool: 'bash',
      pattern: 'reboot',
      title: '$ reboot',
      status: 'pending',
    },
  }
  store.pendingQuestions = {
    'q-1': {
      request_id: 'q-1',
      session_id: 'session-1',
      workspace_id: 'ws-1',
      questions: [{ question: 'Which color?' }],
      status: 'pending',
    },
  }
  const resolvePermission = vi.spyOn(store, 'resolvePermission').mockResolvedValue(undefined)
  const resolveQuestion = vi.spyOn(store, 'resolveQuestion').mockResolvedValue(undefined)
  return { resolvePermission, resolveQuestion }
}

describe('useChatGateActions', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('answers open requests of the chat and reports progress', async () => {
    const { resolvePermission, resolveQuestion } = openChatWithGates()
    const gates = useChatGateActions(() => true)

    const pending = gates.resolvePermission('perm-1', 'once')
    expect(gates.resolving.value).toBe(true)
    await pending
    expect(gates.resolving.value).toBe(false)
    expect(resolvePermission).toHaveBeenCalledWith('session-1', 'perm-1', 'once')

    await gates.submitQuestion('q-1', ['Blue'])
    expect(resolveQuestion).toHaveBeenCalledWith('session-1', 'q-1', ['Blue'], false)
    await gates.skipQuestion('q-1')
    expect(resolveQuestion).toHaveBeenLastCalledWith('session-1', 'q-1', [], true)
    expect(gates.answeringQuestion.value).toBe(false)
  })

  it("does not lock another chat's requests while an answer is on its way", async () => {
    const { resolvePermission, resolveQuestion } = openChatWithGates()
    const store = useHarnessStore()
    let answered!: () => void
    const answer = new Promise<void>((resolve) => (answered = resolve))
    resolvePermission.mockReturnValueOnce(answer)
    resolveQuestion.mockReturnValueOnce(answer)
    const gates = useChatGateActions(() => true)
    const pending = Promise.all([
      gates.resolvePermission('perm-1', 'once'),
      gates.submitQuestion('q-1', ['Blue']),
    ])

    store.sessions.push(buildHarnessSession({ id: 'session-2' }))
    store.pendingPermissions['perm-2'] = {
      ...present(store.pendingPermissions['perm-1']),
      ...{ request_id: 'perm-2', session_id: 'session-2' },
    }
    store.pendingQuestions['q-2'] = {
      ...present(store.pendingQuestions['q-1']),
      ...{ request_id: 'q-2', session_id: 'session-2' },
    }
    store.setActiveSession('session-2')
    expect([gates.resolving.value, gates.answeringQuestion.value]).toEqual([false, false])
    store.setActiveSession('session-1')
    expect([gates.resolving.value, gates.answeringQuestion.value]).toEqual([true, true])

    answered()
    await pending
    expect([gates.resolving.value, gates.answeringQuestion.value]).toEqual([false, false])
  })

  it('ignores unknown requests and a workspace that does not accept prompts', async () => {
    const { resolvePermission, resolveQuestion } = openChatWithGates()
    await useChatGateActions(() => true).resolvePermission('missing', 'reject')
    const locked = useChatGateActions(() => false)
    await locked.resolvePermission('perm-1', 'always')
    await locked.submitQuestion('q-1', ['Blue'])
    expect(resolvePermission).not.toHaveBeenCalled()
    expect(resolveQuestion).not.toHaveBeenCalled()
  })
})
