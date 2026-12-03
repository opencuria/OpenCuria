import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, h } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STORED, writeStored } from '@/lib/browserStorage'
import ScheduledTaskDialogHost from './ScheduledTaskDialogHost.vue'
import { useAuthStore } from '@/stores/auth'
import { useScheduledTaskStore } from '@/stores/scheduledTasks'
import type { ScheduledTask } from '@opencuria/chat-core/scheduledTasks'
import { buildScheduledTask } from '@opencuria/chat-core/scheduledTasks.fixtures'

const api = vi.hoisted(() => ({ list: vi.fn() }))
const socket = vi.hoisted(() => ({ listeners: new Map<string, () => void>() }))
vi.mock('@/services/scheduledTasks.api', () => ({
  listScheduledTasks: api.list,
  createScheduledTask: vi.fn(),
  updateScheduledTask: vi.fn(),
  deleteScheduledTask: vi.fn(),
}))
vi.mock('@/services/socket', () => ({
  onReconnect: vi.fn(() => () => {}),
  onEvent: vi.fn((event: string, callback: () => void) => {
    socket.listeners.set(event, callback)
    return () => socket.listeners.delete(event)
  }),
}))
vi.mock('@/composables/usePolling', () => ({
  usePolling: () => ({ start: vi.fn(), stop: vi.fn() }),
}))

const task = (id: string, nextRun = '2026-10-05T10:00:00Z'): ScheduledTask =>
  buildScheduledTask({
    id,
    name: id,
    workspace_id: 'ws-1',
    prompt: 'test',
    next_run_at: nextRun,
    created_at: nextRun,
    updated_at: nextRun,
  })

const dialogStub = defineComponent({
  props: { open: Boolean },
  emits: ['update:open'],
  setup(props, { emit }) {
    return () =>
      props.open
        ? h('section', { 'data-testid': 'dialog' }, [
            h('button', {
              'data-testid': 'dialog-close',
              onClick: () => {
                emit('update:open', false)
              },
            }),
          ])
        : null
  },
})
const page = defineComponent({ template: '<div />' })
let wrapper: VueWrapper | null = null

async function mountHost(url: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: page },
      { path: '/workspaces/:id', component: page },
    ],
  })
  await router.push(url)
  await router.isReady()
  const pinia = createPinia()
  setActivePinia(pinia)
  const auth = useAuthStore()
  auth.activeOrganizationId = 'org-1'
  const app = defineComponent({
    setup() {
      const store = useScheduledTaskStore()
      return () =>
        h('div', [
          h(
            'button',
            {
              'data-testid': 'task-opener',
              onClick: () => {
                store.openTask('task-1')
              },
            },
            'Open',
          ),
          h(ScheduledTaskDialogHost),
        ])
    },
  })
  wrapper = mount(app, {
    attachTo: document.body,
    global: { plugins: [pinia, router], stubs: { ScheduledTaskDialog: dialogStub } },
  })
  await flushPromises()
  return { router, store: useScheduledTaskStore(), auth }
}

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

beforeEach(() => {
  vi.clearAllMocks()
  writeStored(STORED.activeOrganization, 'org-1')
  api.list.mockResolvedValue([task('task-1'), task('task-2', '2026-10-06T10:00:00Z')])
})

describe('ScheduledTaskDialogHost', () => {
  it('opens a deep-link query and preserves unrelated query params', async () => {
    const { router, store } = await mountHost('/?session=chat-1&scheduledTask=task-1')

    await vi.waitFor(() => {
      expect(store.selectedTaskId).toBe('task-1')
    })
    await vi.waitFor(() => {
      expect(router.currentRoute.value.query.scheduledTask).toBeUndefined()
    })
    expect(store.dialogOpen).toBe(true)
    expect(router.currentRoute.value.query.session).toBe('chat-1')
    expect(api.list).toHaveBeenCalledTimes(1)
  })

  it('does not open from a query after the active organization changes during loading', async () => {
    let resolve!: (tasks: ScheduledTask[]) => void
    api.list.mockReturnValueOnce(new Promise((done) => (resolve = done)))
    const { auth, store } = await mountHost('/?scheduledTask=task-1')
    await vi.waitFor(() => {
      expect(api.list).toHaveBeenCalledTimes(1)
    })

    auth.activeOrganizationId = 'org-2'
    resolve([task('task-1')])
    await flushPromises()

    expect(store.dialogOpen).toBe(false)
    expect(store.tasks).toEqual([])
  })

  it('does not open over a route change while a deep link is loading', async () => {
    let resolve!: (tasks: ScheduledTask[]) => void
    api.list.mockReturnValueOnce(new Promise((done) => (resolve = done)))
    const { router, store } = await mountHost('/?scheduledTask=task-1')
    await vi.waitFor(() => {
      expect(api.list).toHaveBeenCalledTimes(1)
    })

    await router.push('/workspaces/ws-1?session=chat-2')
    resolve([task('task-1')])
    await flushPromises()

    expect(store.dialogOpen).toBe(false)
    expect(router.currentRoute.value.fullPath).toBe('/workspaces/ws-1?session=chat-2')
  })

  it('retains the requested task on load failure instead of creating a new task', async () => {
    api.list.mockRejectedValueOnce(new Error('offline'))
    const { store } = await mountHost('/?scheduledTask=task-from-link')

    await vi.waitFor(() => {
      expect(store.dialogOpen).toBe(true)
    })
    expect(store.selectedTaskId).toBe('task-from-link')
    expect(store.tasks).toEqual([])
    expect(wrapper?.find('[data-testid="dialog"]').exists()).toBe(true)
    expect(api.list).toHaveBeenCalledTimes(1)
  })
})
