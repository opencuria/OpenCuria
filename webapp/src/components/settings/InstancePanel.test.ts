import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { InstanceUpdate } from '@opencuria/client/types/instance'
import { changeInstanceUpdate, getInstanceUpdate } from '@/services/instance.api'
import { serverReturns } from '@/services/socketEvents.fixtures'
import InstancePanel from './InstancePanel.vue'

vi.mock('@/services/instance.api', () => ({
  getInstanceUpdate: vi.fn(),
  changeInstanceUpdate: vi.fn(),
}))
vi.mock('@/services/socket', async () =>
  (await import('@/services/socketEvents.fixtures')).socketModule(),
)

const COMMAND = 'sudo opencuria update'

function state(overrides: Partial<InstanceUpdate> = {}): InstanceUpdate {
  return {
    version: '1.4',
    available: null,
    changes_url: null,
    command: null,
    check_enabled: true,
    checked_at: '2026-01-01T10:00:00Z',
    finishing_runs: 0,
    ...overrides,
  }
}

const newer = state({
  available: '1.5',
  command: COMMAND,
  changes_url: 'https://github.com/opencuria/OpenCuria/releases/tag/v1.5',
})
const CHECK = '[data-testid="instance-update-check"]'

async function mountPanel(update: InstanceUpdate = state()) {
  vi.mocked(getInstanceUpdate).mockResolvedValue(update)
  const panel = mount(InstancePanel)
  await flushPromises()
  return panel
}

enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.mocked(getInstanceUpdate).mockReset()
  vi.mocked(changeInstanceUpdate).mockReset()
  vi.useFakeTimers({ now: new Date('2026-01-01T12:00:00Z') })
})
afterEach(() => {
  vi.useRealTimers()
})

describe('InstancePanel', () => {
  it('shows the version and when a newer one was last looked for', async () => {
    const panel = await mountPanel()
    expect(panel.text()).toContain('OpenCuria 1.4')
    expect(panel.text()).toContain('No newer version found · checked 2h ago')
    expect(panel.find('code').exists()).toBe(false)
    expect((await mountPanel(state({ checked_at: null }))).text()).not.toContain('checked')
  })

  it('names a newer version with its changes and the command that installs it', async () => {
    const panel = await mountPanel(newer)
    expect(panel.text()).toContain('Version 1.5 is available')
    expect(panel.text()).not.toContain('No newer version')
    expect(panel.get('a').attributes('href')).toBe(newer.changes_url)
    expect(panel.get('code').text()).toBe(COMMAND)
    expect(panel.find('button[aria-label="Copy update command"]').exists()).toBe(true)
  })

  it('offers a development checkout neither a check nor an update', async () => {
    const panel = await mountPanel(state({ version: '0.0-local', checked_at: null }))
    expect(panel.text()).toContain('Development version')
    expect(panel.text()).not.toContain('No newer version')
    expect(panel.find(CHECK).exists()).toBe(false)
  })

  it('follows the runs the release before still finishes until there are none', async () => {
    const panel = await mountPanel(state({ finishing_runs: 2 }))
    expect(panel.text()).toContain('2 runs are still finishing on the previous version.')
    vi.mocked(getInstanceUpdate).mockResolvedValue(state({ finishing_runs: 1 }))
    await vi.advanceTimersByTimeAsync(10_000)
    expect(panel.text()).toContain('1 run is still finishing on the previous version.')
    vi.mocked(getInstanceUpdate).mockResolvedValue(state())
    await vi.advanceTimersByTimeAsync(10_000)
    expect(panel.find('[data-testid="instance-finishing-runs"]').exists()).toBe(false)
    vi.mocked(getInstanceUpdate).mockClear()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(getInstanceUpdate).not.toHaveBeenCalled()
  })

  it('switches the check off and forgets the version it had found', async () => {
    const panel = await mountPanel(newer)
    let save!: (update: InstanceUpdate) => void
    let answerLate!: (update: InstanceUpdate) => void
    vi.mocked(changeInstanceUpdate).mockReturnValue(new Promise((resolve) => (save = resolve)))
    await panel.get(CHECK).trigger('click')
    expect(changeInstanceUpdate).toHaveBeenCalledExactlyOnceWith({ check_enabled: false })
    expect(panel.get(CHECK).attributes('disabled')).toBeDefined()
    // What was asked while the change was on its way does not turn it back.
    vi.mocked(getInstanceUpdate).mockReturnValue(new Promise((resolve) => (answerLate = resolve)))
    serverReturns()
    save(state({ check_enabled: false }))
    await flushPromises()
    answerLate(newer)
    await flushPromises()
    expect(panel.get(CHECK).attributes('aria-checked')).toBe('false')
    expect(panel.find('[data-testid="instance-update"]').exists()).toBe(false)
    expect(panel.text()).not.toContain('No newer version')
  })

  it('leaves the switch where it was when saving failed and says so', async () => {
    const panel = await mountPanel()
    vi.mocked(changeInstanceUpdate).mockRejectedValueOnce(new Error('No answer'))
    await panel.get(CHECK).trigger('click')
    await flushPromises()
    expect(panel.get('[role="alert"]').text()).toBe('No answer')
    expect(panel.get(CHECK).attributes('aria-checked')).toBe('true')
    vi.mocked(changeInstanceUpdate).mockResolvedValue(state({ check_enabled: false }))
    await panel.get(CHECK).trigger('click')
    await flushPromises()
    expect(panel.find('[role="alert"]').exists()).toBe(false)
  })

  it('keeps what it shows while the server is away and reloads once it is back', async () => {
    const panel = await mountPanel()
    vi.mocked(getInstanceUpdate).mockRejectedValueOnce(new Error('No answer'))
    serverReturns()
    await flushPromises()
    expect(panel.text()).toContain('OpenCuria 1.4')
    vi.mocked(getInstanceUpdate).mockResolvedValue(state({ version: '1.5' }))
    serverReturns()
    await flushPromises()
    expect(panel.text()).toContain('OpenCuria 1.5')
  })

  it('says why there is nothing to show', async () => {
    vi.mocked(getInstanceUpdate).mockRejectedValue(new Error('Instance admins only'))
    const panel = mount(InstancePanel)
    await flushPromises()
    expect(panel.text()).toContain('Instance admins only')
  })
})
