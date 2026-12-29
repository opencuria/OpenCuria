import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, nextTick, reactive, ref } from 'vue'
import {
  getActiveWorkspaceDraftId,
  readWorkspaceDraft,
  saveWorkspaceDraft,
  type WorkspaceDraftFields,
} from '@/lib/workspaceDraft'
import {
  useWorkspaceDraftHandoff,
  workspaceReturnPath,
  type WorkspaceDraftHandoffOptions,
} from './useWorkspaceDraftHandoff'

const mocks = vi.hoisted(() => ({ push: vi.fn(), error: vi.fn() }))
const auth = reactive({
  initialized: true,
  user: { id: 1 },
  activeOrganizationId: 'org-1',
})
vi.mock('vue-router', () => ({ useRouter: () => ({ push: mocks.push }) }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))
vi.mock('@/stores/notifications', () => ({ useNotificationStore: () => ({ error: mocks.error }) }))

const identity = { userId: 1, organizationId: 'org-1' }
const fields: WorkspaceDraftFields = {
  mode: 'create',
  name: 'Configured',
  credentialIds: ['credential-1'],
  pluginIds: ['plugin-1'],
}

function setup(options: Partial<WorkspaceDraftHandoffOptions> = {}) {
  const open = ref(false)
  const resetFields = vi.fn()
  let handoff!: ReturnType<typeof useWorkspaceDraftHandoff>
  const wrapper = mount(
    defineComponent({
      setup() {
        handoff = useWorkspaceDraftHandoff({ open, resetFields, ...options })
        return () => null
      },
    }),
  )
  return { open, resetFields, handoff, wrapper }
}

beforeEach(() => {
  vi.clearAllMocks()
  Object.assign(auth, { initialized: true, user: { id: 1 }, activeOrganizationId: 'org-1' })
})
afterEach(() => vi.useRealTimers())

describe('useWorkspaceDraftHandoff', () => {
  it('restores a draft once the signed-in identity is known', async () => {
    const saved = saveWorkspaceDraft(fields, identity, '/workspaces')
    auth.initialized = false
    const restore = vi.fn(() => true)
    const { open, handoff } = setup({ resumeDraftId: () => saved.id, restore })
    expect(restore).not.toHaveBeenCalled()

    auth.initialized = true
    await nextTick()

    expect(restore).toHaveBeenCalledWith(expect.objectContaining({ name: 'Configured' }))
    expect(handoff.restoringDraftId.value).toBe(saved.id)
    expect(open.value).toBe(true)
  })

  it('reports a draft that belongs to another dialog without opening', () => {
    const saved = saveWorkspaceDraft(fields, identity, '/workspaces')
    const { open, handoff } = setup({ resumeDraftId: () => saved.id, restore: () => false })

    expect(open.value).toBe(false)
    expect(handoff.restoringDraftId.value).toBeNull()
    expect(handoff.draftError.value).toContain('(mismatch)')
  })

  it('replaces the restored draft and routes to the credential settings', async () => {
    const restored = saveWorkspaceDraft(fields, identity, '/workspaces')
    const onHandoff = vi.fn()
    const { open, handoff } = setup({
      resumeDraftId: () => restored.id,
      restore: () => true,
      onHandoff,
    })

    await handoff.handoff({ ...fields, name: 'Changed' }, '/workspaces', { serviceId: 'svc-1' })

    const next = getActiveWorkspaceDraftId()
    expect(next).not.toBe(restored.id)
    expect(readWorkspaceDraft(restored.id, identity).status).toBe('missing')
    expect(readWorkspaceDraft(next, identity)).toMatchObject({
      status: 'ok',
      draft: { returnPath: '/workspaces', fields: { name: 'Changed' } },
    })
    expect(onHandoff).toHaveBeenCalledOnce()
    expect(open.value).toBe(false)
    expect(handoff.restoringDraftId.value).toBeNull()
    expect(mocks.push).toHaveBeenCalledWith({
      path: '/',
      query: { settings: 'credentials', add_credential: 'svc-1', workspace_draft: next },
    })
  })

  it('stays open and reports a draft that cannot be saved', async () => {
    const onSaveError = vi.fn()
    const { open, handoff } = setup({ onSaveError })
    open.value = true

    await handoff.handoff(fields, 'https://evil.test')

    expect(open.value).toBe(true)
    expect(handoff.draftError.value).toBe('Workspace return route is not supported.')
    expect(onSaveError).toHaveBeenCalledWith('Workspace return route is not supported.')
    expect(mocks.error).toHaveBeenCalledWith('Draft not saved', expect.any(String))
    expect(mocks.push).not.toHaveBeenCalled()
  })

  it('discards the restored draft on close and resets the form after the animation', async () => {
    vi.useFakeTimers()
    const saved = saveWorkspaceDraft(fields, identity, '/workspaces')
    const { open, resetFields, handoff } = setup({
      resumeDraftId: () => saved.id,
      restore: () => true,
    })

    handoff.close()
    expect(readWorkspaceDraft(saved.id, identity).status).toBe('missing')
    open.value = true
    await nextTick()
    vi.advanceTimersByTime(300)
    expect(resetFields).not.toHaveBeenCalled()

    handoff.close()
    vi.advanceTimersByTime(300)
    expect(resetFields).toHaveBeenCalledOnce()
  })

  it('drops the pending form reset when the dialog unmounts during the animation', () => {
    vi.useFakeTimers()
    const { resetFields, handoff, wrapper } = setup()

    handoff.close()
    wrapper.unmount()
    vi.advanceTimersByTime(300)

    expect(resetFields).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('returns to the workspace list or page only', () => {
    expect(workspaceReturnPath('/workspaces')).toBe('/workspaces')
    expect(workspaceReturnPath('/workspaces/ws-1')).toBe('/workspaces/ws-1')
    expect(workspaceReturnPath('/chat/abc')).toBe('/')
  })
})
