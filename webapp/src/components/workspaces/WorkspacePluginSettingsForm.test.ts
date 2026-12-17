import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import WorkspacePluginSettingsForm from './WorkspacePluginSettingsForm.vue'
import * as pluginsApi from '@/services/plugins.api'
import type { WorkspacePluginSettings } from '@opencuria/chat-core/plugins'

vi.mock('@/services/plugins.api', () => ({
  workspaceSettings: vi.fn(),
  setWorkspaceSettings: vi.fn(),
}))
const listMock = vi.mocked(pluginsApi.workspaceSettings)
const saveMock = vi.mocked(pluginsApi.setWorkspaceSettings)

function jira(
  values: Record<string, string> = {},
  missing: string[] = [],
): WorkspacePluginSettings {
  return {
    plugin_id: 'p-jira',
    plugin_name: 'Jira',
    settings: [
      {
        key: 'site',
        label: 'Site',
        description: 'Your site',
        type: 'text',
        required: true,
        default: '',
        options: [],
      },
      {
        key: 'verbose',
        label: 'Verbose',
        description: 'More output',
        type: 'boolean',
        required: false,
        default: 'false',
        options: [],
      },
    ],
    values: { site: '', verbose: 'false', ...values },
    missing,
  }
}

describe('WorkspacePluginSettingsForm', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('loads when active, edits a value and saves it', async () => {
    listMock.mockResolvedValue([jira({}, ['Site'])])
    saveMock.mockResolvedValue(jira({ site: 'acme' }))
    const wrapper = mount(WorkspacePluginSettingsForm, {
      props: { workspaceId: 'ws-1', active: false },
    })
    expect(listMock).not.toHaveBeenCalled()
    await wrapper.setProps({ active: true })
    await flushPromises()

    expect(wrapper.text()).toContain('Agents get this plugin once Site is set.')
    const save = wrapper.get('[data-testid="workspace-plugin-settings-save-p-jira"]')
    expect(save.attributes('disabled')).toBeDefined()
    await wrapper.get('#plugin-setting-p-jira-site').setValue('acme')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(saveMock).toHaveBeenCalledWith('ws-1', 'p-jira', { site: 'acme', verbose: 'false' })
    expect(wrapper.text()).not.toContain('Agents get this plugin once')
  })

  it('shows why values were not saved and hides without plugins', async () => {
    listMock.mockResolvedValueOnce([jira()]).mockResolvedValueOnce([])
    saveMock.mockRejectedValue(new Error('Site is too long'))
    const wrapper = mount(WorkspacePluginSettingsForm, {
      props: { workspaceId: 'ws-1', active: true },
    })
    await flushPromises()

    await wrapper.get('#plugin-setting-p-jira-site').setValue('x')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe('Site is too long')

    await wrapper.setProps({ workspaceId: 'ws-2' })
    await flushPromises()
    expect(wrapper.find('[data-testid="workspace-plugin-settings"]').exists()).toBe(false)
  })
})
