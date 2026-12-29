import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import { useAuthStore } from '@/stores/auth'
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

  it('shows no install command when registration fails', async () => {
    runnerStore.createRunner.mockResolvedValue(null)
    const wrapper = mount(CreateRunnerDialog, { global: { stubs: dialogStubs } })

    await wrapper.find('#create-runner-form').trigger('submit')
    await flushPromises()

    expect(wrapper.text()).not.toContain('install.sh')
    expect(wrapper.find('#create-runner-form').exists()).toBe(true)
  })

  it('registers an organization runner without asking others than instance admins', async () => {
    const wrapper = mount(CreateRunnerDialog, { global: { stubs: dialogStubs } })
    expect(wrapper.find('#create-instance-runner').exists()).toBe(false)

    await wrapper.find('input').setValue('edge-1')
    await wrapper.find('#create-runner-form').trigger('submit')
    expect(runnerStore.createRunner).toHaveBeenCalledWith('edge-1', false)
  })

  it('lets instance admins register a runner serving all organizations', async () => {
    useAuthStore().user = {
      id: 1,
      email: 'root@example.test',
      first_name: '',
      last_name: '',
      is_instance_admin: true,
      has_password: true,
    }
    const wrapper = mount(CreateRunnerDialog, { global: { stubs: dialogStubs } })

    const toggle = wrapper.get('#create-instance-runner')
    expect(toggle.attributes('aria-checked')).toBe('false')
    await toggle.trigger('click')
    await wrapper.find('#create-runner-form').trigger('submit')
    expect(runnerStore.createRunner).toHaveBeenCalledWith('', true)
  })
})
