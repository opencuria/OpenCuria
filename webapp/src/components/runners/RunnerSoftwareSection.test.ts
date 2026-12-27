import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Runner } from '@opencuria/client/types/runners'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'
import { updateRunner } from '@/services/runners.api'
import { useRunnerStore } from '@/stores/runners'
import RunnerSoftwareSection from './RunnerSoftwareSection.vue'

const notifications = vi.hoisted(() => ({ error: vi.fn() }))
vi.mock('@/stores/notifications', () => ({ useNotificationStore: () => notifications }))
vi.mock('@/services/runners.api', () => ({ updateRunner: vi.fn() }))

function managed(autoUpdate: boolean, overrides: Partial<Runner> = {}): Runner {
  return buildRunner({
    id: 'r1',
    version: '1.5',
    update: {
      available: null,
      state: '',
      target: null,
      reason: null,
      too_old: false,
      can_update: false,
      auto_update: autoUpdate,
    },
    ...overrides,
  })
}

const SWITCH = '[data-testid="runner-auto-update"]'

enableAutoUnmount(afterEach)
beforeEach(() => {
  setActivePinia(createPinia())
  notifications.error.mockReset()
  vi.mocked(updateRunner).mockReset()
})

describe('RunnerSoftwareSection', () => {
  it('stays away for users who do not manage the runner', () => {
    const section = mount(RunnerSoftwareSection, { props: { runner: buildRunner() } })
    expect(section.find('[data-testid="runner-software"]').exists()).toBe(false)
  })

  it('names the version, also of a runner that never told it', () => {
    const text = (runner: Runner) =>
      mount(RunnerSoftwareSection, { props: { runner } }).get('p').text()
    expect(text(managed(false))).toBe('Version 1.5')
    expect(text(managed(false, { version: null }))).toBe('Version before 1.0')
    expect(text(managed(false, { version: null, connected_at: null }))).toBe('Version unknown')
  })

  it('switches automatic updates once at a time and keeps what the server saved', async () => {
    const store = useRunnerStore()
    store.runners = [managed(false)]
    let answer!: (runner: Runner) => void
    vi.mocked(updateRunner).mockReturnValue(new Promise((resolve) => (answer = resolve)))
    const section = mount(RunnerSoftwareSection, { props: { runner: managed(false) } })
    expect(section.get(SWITCH).attributes('aria-checked')).toBe('false')
    await section.get(SWITCH).trigger('click')
    expect(updateRunner).toHaveBeenCalledExactlyOnceWith('r1', { auto_update: true })
    expect(section.get(SWITCH).attributes('disabled')).toBeDefined()
    answer(managed(true))
    await flushPromises()
    expect(store.runners[0]?.update?.auto_update).toBe(true)
    expect(section.get(SWITCH).attributes('disabled')).toBeUndefined()
  })

  it('leaves the switch where it was when saving failed', async () => {
    vi.mocked(updateRunner).mockRejectedValue(new Error('No answer'))
    const section = mount(RunnerSoftwareSection, { props: { runner: managed(true) } })
    await section.get(SWITCH).trigger('click')
    await flushPromises()
    expect(section.get(SWITCH).attributes('aria-checked')).toBe('true')
    expect(notifications.error).toHaveBeenCalledExactlyOnceWith('Setting not saved', 'No answer')
  })
})
