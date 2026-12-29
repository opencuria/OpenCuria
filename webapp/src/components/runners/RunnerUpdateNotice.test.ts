import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Runner } from '@opencuria/client/types/runners'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'
import { listRunners, startRunnerUpdate } from '@/services/runners.api'
import { useRunnerStore } from '@/stores/runners'
import RunnerUpdateNotice from './RunnerUpdateNotice.vue'

const notifications = vi.hoisted(() => ({ error: vi.fn() }))
vi.mock('@/stores/notifications', () => ({ useNotificationStore: () => notifications }))
vi.mock('@/services/runners.api', () => ({ listRunners: vi.fn(), startRunnerUpdate: vi.fn() }))

type RunnerUpdate = NonNullable<Runner['update']>

function updatable(update: Partial<RunnerUpdate> = {}, runner: Partial<Runner> = {}): Runner {
  return buildRunner({
    id: 'r1',
    version: '1.4',
    update: {
      available: '1.5',
      state: '',
      target: null,
      reason: null,
      too_old: false,
      can_update: true,
      auto_update: false,
      ...update,
    },
    ...runner,
  })
}

const mountNotice = (runner: Runner) => mount(RunnerUpdateNotice, { props: { runner } })
const START = '[data-testid="runner-update-start"]'

enableAutoUnmount(afterEach)
beforeEach(() => {
  setActivePinia(createPinia())
  notifications.error.mockReset()
  vi.mocked(listRunners).mockReset()
  vi.mocked(startRunnerUpdate).mockReset()
})

describe('RunnerUpdateNotice', () => {
  it('says nothing about a runner that is current or not managed by the user', () => {
    expect(mountNotice(buildRunner()).text()).toBe('')
    expect(mountNotice(updatable({ available: null })).text()).toBe('')
  })

  it('starts the update once and shows what the server answers', async () => {
    const store = useRunnerStore()
    store.runners = [updatable()]
    let answer!: (runner: Runner) => void
    vi.mocked(startRunnerUpdate).mockReturnValue(new Promise((resolve) => (answer = resolve)))
    const notice = mountNotice(updatable())
    expect(notice.text()).toContain('Update to 1.5 available')
    await notice.get(START).trigger('click')
    expect(notice.get(START).attributes('disabled')).toBeDefined()
    await notice.get(START).trigger('click')
    expect(startRunnerUpdate).toHaveBeenCalledExactlyOnceWith('r1')
    answer(updatable({ state: 'waiting', target: '1.5', can_update: false }))
    await flushPromises()
    expect(store.runners[0]?.update?.state).toBe('waiting')
  })

  it('says why the server refused and shows the runner as it is by now', async () => {
    const store = useRunnerStore()
    vi.mocked(startRunnerUpdate).mockRejectedValue(new Error('This runner is offline'))
    vi.mocked(listRunners).mockResolvedValue([updatable({}, { status: 'offline' })])
    const notice = mountNotice(updatable())
    await notice.get(START).trigger('click')
    await flushPromises()
    expect(notifications.error).toHaveBeenCalledExactlyOnceWith(
      'Update not started',
      'This runner is offline',
    )
    expect(store.runners[0]?.status).toBe('offline')
    expect(notice.get(START).attributes('disabled')).toBeUndefined()
  })

  it.each([
    ['waiting', 'starts after the running image build'],
    ['preparing', 'Preparing the update to 1.5'],
    ['switching', 'Switching to 1.5'],
  ] as const)('shows the progress of an update that is %s without a button', (state, text) => {
    const notice = mountNotice(updatable({ state, target: '1.5', can_update: false }))
    expect(notice.get('[role="status"]').text()).toContain(text)
    expect(notice.find(START).exists()).toBe(false)
  })

  it('says why an update failed and offers another try', () => {
    const notice = mountNotice(
      updatable({ state: 'failed', target: '1.5', reason: 'Not enough disk space.' }),
    )
    expect(notice.get('[role="alert"]').text()).toBe('Update to 1.5 failed. Not enough disk space.')
    expect(notice.get(START).text()).toBe('Try again')
  })

  it('gives the command for the host where the runner cannot update itself', () => {
    const notice = mountNotice(updatable({ too_old: true, can_update: false }))
    expect(notice.text()).toContain('Too old for this OpenCuria')
    expect(notice.find(START).exists()).toBe(false)
    expect(notice.get('code').text()).toBe('sudo opencuria update')
    expect(notice.find('button[aria-label="Copy update command"]').exists()).toBe(true)
  })

  it('confirms an update that ended while it was watched, not an old one', async () => {
    const done = updatable({ available: null, state: 'done', target: '1.5' }, { version: '1.5' })
    expect(mountNotice(done).text()).toBe('')
    const notice = mountNotice(updatable({ state: 'switching', target: '1.5' }))
    await notice.setProps({ runner: done })
    expect(notice.text()).toBe('Updated to 1.5')
    await notice.setProps({ runner: updatable({ available: '1.6' }, { version: '1.5' }) })
    expect(notice.text()).toContain('Update to 1.6 available')
  })
})
