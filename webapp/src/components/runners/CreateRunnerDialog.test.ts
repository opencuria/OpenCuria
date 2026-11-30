import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import { useNotificationStore } from '@/stores/notifications'
import CreateRunnerDialog from './CreateRunnerDialog.vue'
import { dialogStubs } from '@/components/ui/stubs.fixtures'

const runnerStore = vi.hoisted(() => ({ createRunner: vi.fn() }))
const config = vi.hoisted(() => ({ wsBaseUrl: 'https://opencuria.example.com' }))
vi.mock('@/stores/runners', () => ({ useRunnerStore: () => runnerStore }))
vi.mock('@/services/config', () => ({
  getConfig: () => ({ apiBaseUrl: '/api/v1', wsBaseUrl: config.wsBaseUrl }),
}))

describe('CreateRunnerDialog token copy', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    config.wsBaseUrl = 'https://opencuria.example.com'
    runnerStore.createRunner.mockResolvedValue({
      id: 'runner-1',
      name: 'Runner',
      api_token: 'secret-runner-token',
      control_plane_version: 'latest',
    })
  })

  it('copies a newly created runner token with silent feedback', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.assign(navigator, { clipboard: { writeText } })
    const notificationInfo = vi.spyOn(useNotificationStore(), 'info')
    const wrapper = mount(CreateRunnerDialog, { global: { stubs: dialogStubs } })

    await wrapper.find('#create-runner-form').trigger('submit')
    await flushPromises()
    const copy = wrapper.findComponent({ name: 'CopyButton' })
    expect(copy.props('label')).toBe('runner token')

    await copy.trigger('click')
    await flushPromises()

    expect(writeText).toHaveBeenCalledWith('secret-runner-token')
    expect(copy.attributes('aria-label')).toBe('Copied')
    expect(notificationInfo).not.toHaveBeenCalled()
  })

  async function installCommand(): Promise<unknown> {
    const wrapper = mount(CreateRunnerDialog, { global: { stubs: dialogStubs } })
    await wrapper.find('#create-runner-form').trigger('submit')
    await flushPromises()
    return wrapper
      .findAllComponents({ name: 'CopyButton' })
      .find((button) => button.props('label') === 'install command')
      ?.props('text')
  }

  it('passes the plain HTTP consent on to runners of an HTTP control plane', async () => {
    config.wsBaseUrl = 'http://203.0.113.7'

    expect(await installCommand()).toBe(
      'curl -fsSL https://opencuria.dev/install.sh' +
        ' | sudo bash -s -- runner --url http://203.0.113.7' +
        ' --token secret-runner-token --insecure-http',
    )
  })

  it('pins runners to the version of a pinned control plane', async () => {
    runnerStore.createRunner.mockResolvedValue({
      id: 'runner-1',
      name: 'Runner',
      api_token: 'secret-runner-token',
      control_plane_version: 'v1.0.0',
    })

    expect(await installCommand()).toBe(
      'curl -fsSL https://opencuria.dev/install.sh' +
        ' | sudo bash -s -- runner --url https://opencuria.example.com' +
        ' --token secret-runner-token --version v1.0.0',
    )
  })

  it('shows no install command when registration fails', async () => {
    runnerStore.createRunner.mockResolvedValue(null)
    const wrapper = mount(CreateRunnerDialog, { global: { stubs: dialogStubs } })

    await wrapper.find('#create-runner-form').trigger('submit')
    await flushPromises()

    expect(wrapper.text()).not.toContain('install.sh')
    expect(wrapper.find('#create-runner-form').exists()).toBe(true)
  })
})
