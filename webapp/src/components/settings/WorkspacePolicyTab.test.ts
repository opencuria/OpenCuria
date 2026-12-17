import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import WorkspacePolicyTab from './WorkspacePolicyTab.vue'
import * as organizationsApi from '@/services/organizations.api'
import { useAuthStore } from '@/stores/auth'

vi.mock('@/services/organizations.api', () => ({
  getOrganization: vi.fn(),
  updateOrganizationWorkspacePolicy: vi.fn(),
}))
vi.mock('@/services/plugins.api', () => ({
  listCorePlugins: vi.fn(() =>
    Promise.resolve([{ id: 'cua', name: 'Computer Use', description: 'Desktop.', enabled: true }]),
  ),
  setCorePlugin: vi.fn(),
}))
vi.mock('vue-sonner', () => ({ toast: { error: vi.fn() } }))
enableAutoUnmount(afterEach)
afterEach(() => vi.useRealTimers())
const organization = {
  id: 'org-1',
  name: 'Acme',
  slug: 'acme',
  role: 'admin' as const,
  workspace_auto_stop_timeout_minutes: null as number | null,
  image_versions_to_keep: 2,
  created_at: '2026-01-01T00:00:00.000Z',
}
const getOrganizationMock = vi.mocked(organizationsApi.getOrganization)
const updatePolicyMock = vi.mocked(organizationsApi.updateOrganizationWorkspacePolicy)
async function autosave() {
  await vi.advanceTimersByTimeAsync(500)
  await flushPromises()
}

describe('WorkspacePolicyTab', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    useAuthStore().activeOrganizationId = 'org-1'
    useAuthStore().organizations = [{ ...organization }]
    vi.useFakeTimers()
    vi.clearAllMocks()
    getOrganizationMock.mockResolvedValue({ ...organization })
    updatePolicyMock.mockImplementation((_id, payload) =>
      Promise.resolve({
        ...organization,
        workspace_auto_stop_timeout_minutes:
          payload.workspace_auto_stop_timeout_minutes === undefined
            ? organization.workspace_auto_stop_timeout_minutes
            : payload.workspace_auto_stop_timeout_minutes,
        image_versions_to_keep:
          payload.image_versions_to_keep ?? organization.image_versions_to_keep,
      }),
    )
  })

  it('loads without a write or Save button and autosaves the policy switch', async () => {
    const wrapper = mount(WorkspacePolicyTab)
    await flushPromises()
    await autosave()
    expect(updatePolicyMock).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain('Save Policy')
    expect(wrapper.get('[data-testid="core-capabilities"]').text()).toContain('Computer Use')
    expect(wrapper.get('#workspace-auto-stop').attributes('aria-checked')).toBe('false')
    await wrapper.get('#workspace-auto-stop').trigger('click')
    await autosave()
    expect(updatePolicyMock).toHaveBeenCalledWith('org-1', {
      workspace_auto_stop_timeout_minutes: 240,
      image_versions_to_keep: 2,
    })
    expect(wrapper.get('[data-testid="workspace-policy-status"]').text()).toBe('All changes saved')
  })

  it('keeps blank and invalid input local until a valid timeout is entered', async () => {
    getOrganizationMock.mockResolvedValue({
      ...organization,
      workspace_auto_stop_timeout_minutes: 60,
    })
    const wrapper = mount(WorkspacePolicyTab)
    await flushPromises()
    for (const value of ['', '0', '1.5', '10081']) {
      await wrapper.get('#auto-stop-minutes').setValue(value)
      await autosave()
      expect(updatePolicyMock).not.toHaveBeenCalled()
      expect(wrapper.find('[role="alert"]').exists()).toBe(true)
    }
    await wrapper.get('#auto-stop-minutes').setValue('120')
    await autosave()
    expect(updatePolicyMock).toHaveBeenCalledWith('org-1', {
      workspace_auto_stop_timeout_minutes: 120,
      image_versions_to_keep: 2,
    })
  })

  it('retains the form and input after an error and retries in place', async () => {
    updatePolicyMock.mockRejectedValueOnce(new Error('offline'))
    const wrapper = mount(WorkspacePolicyTab)
    await flushPromises()
    await wrapper.get('#image-versions-to-keep').setValue('4')
    await autosave()
    expect(wrapper.get('input').element.value).toBe('4')
    expect(wrapper.text()).toContain('offline')
    await wrapper.get('[data-testid="workspace-policy-status"] button').trigger('click')
    await flushPromises()
    expect(updatePolicyMock).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('All changes saved')
  })
})
