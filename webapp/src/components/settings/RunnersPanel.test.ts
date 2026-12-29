import { mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { beforeEach, it, expect, vi } from 'vitest'
import type { Runner } from '@opencuria/client/types/runners'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'
import { serverSends } from '@/services/socketEvents.fixtures'
import RunnersPanel from './RunnersPanel.vue'
const store = reactive({
  runners: [] as Runner[],
  loading: false,
  loaded: true,
  error: null,
  fetchRunners: vi.fn(() => Promise.resolve()),
})
const auth = reactive({ isAdmin: true, isInstanceAdmin: false })
vi.mock('@/stores/runners', () => ({ useRunnerStore: () => store }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))
vi.mock('@/services/socket', async () =>
  (await import('@/services/socketEvents.fixtures')).socketModule(),
)
vi.mock('@/composables/usePolling', () => ({ usePolling: () => ({ start: vi.fn() }) }))
const stubs = {
  CreateRunnerDialog: true,
  RunnerList: {
    props: ['runners'],
    emits: ['select'],
    template: '<button @click="$emit(\'select\', runners[0])">Select runner</button>',
  },
  RunnerStorageDetail: {
    name: 'RunnerStorageDetail',
    props: ['runner', 'initialTab'],
    emits: ['back'],
    template:
      '<div>{{ runner.name }} {{ runner.status }}<button @click="$emit(\'back\')">Back</button></div>',
  },
}
beforeEach(() => {
  store.runners = [buildRunner({ id: 'r', name: 'Selected runner', status: 'online' })]
  store.loading = false
  store.loaded = true
  store.fetchRunners.mockClear()
  auth.isAdmin = true
  auth.isInstanceAdmin = false
})
it('derives selection from refreshed data and handles removal and changed links', async () => {
  const w = mount(RunnersPanel, { props: { runnerId: 'r' }, global: { stubs } })
  store.runners = [buildRunner({ id: 'r', name: 'Renamed', status: 'offline' })]
  await w.vm.$nextTick()
  expect(w.text()).toContain('Renamed offline')
  store.runners = []
  await w.vm.$nextTick()
  expect(w.text()).toContain('Select runner')
  store.runners = [buildRunner({ id: 'other', name: 'Other', status: 'online' })]
  await w.setProps({ runnerId: 'other' })
  expect(w.text()).toContain('Other online')
  await w.get('button').trigger('click')
  await w.get('button').trigger('click')
  store.runners = [buildRunner({ id: 'other', name: 'Poll update', status: 'offline' })]
  await w.vm.$nextTick()
  expect(w.text()).toContain('Poll update offline')
  w.unmount()
})
it('opens no storage detail of an instance runner for organization admins', async () => {
  store.runners = [
    buildRunner({ id: 'i', name: 'Shared', status: 'online', organization_id: null }),
  ]
  const w = mount(RunnersPanel, { props: { runnerId: 'i' }, global: { stubs } })
  expect(w.findComponent({ name: 'RunnerStorageDetail' }).exists()).toBe(false)
  expect(w.text()).toContain('Select runner')
  auth.isInstanceAdmin = true
  await w.vm.$nextTick()
  expect(w.text()).toContain('Shared online')
  w.unmount()
})

it('follows the updates of runners as long as it is open', () => {
  const w = mount(RunnersPanel, { global: { stubs } })
  serverSends('runner:update_changed', { runner_id: 'r' })
  expect(store.fetchRunners).toHaveBeenCalledOnce()
  w.unmount()
  serverSends('runner:update_changed', { runner_id: 'r' })
  expect(store.fetchRunners).toHaveBeenCalledOnce()
})
