import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import PluginSourceImport from './PluginSourceImport.vue'
import * as pluginsApi from '@/services/plugins.api'
import type { PluginImport, SkillImport } from '@opencuria/chat-core/plugins'

vi.mock('@/services/plugins.api', () => ({
  importSkills: vi.fn(),
  importSkillsZip: vi.fn(),
  importPlugin: vi.fn(),
}))
const skillsMock = vi.mocked(pluginsApi.importSkills)
const zipMock = vi.mocked(pluginsApi.importSkillsZip)
const pluginMock = vi.mocked(pluginsApi.importPlugin)

const skills: SkillImport = { skills: [], notices: ['left out x'] }

describe('PluginSourceImport', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('imports skills from a source and emits them', async () => {
    skillsMock.mockResolvedValue(skills)
    const wrapper = mount(PluginSourceImport, { props: { kind: 'skills' } })

    await wrapper.get('[data-testid="plugin-import-skills-source"]').setValue(' acme/skills/pdf ')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(skillsMock).toHaveBeenCalledWith('acme/skills/pdf')
    expect(wrapper.emitted('skills')).toEqual([[skills]])
  })

  it('imports a Claude Code plugin and shows a failure', async () => {
    const plugin = { name: 'Notes' } as PluginImport
    pluginMock.mockResolvedValueOnce(plugin).mockRejectedValueOnce(new Error('Not found'))
    const wrapper = mount(PluginSourceImport, { props: { kind: 'plugin' } })
    const input = wrapper.get('[data-testid="plugin-import-plugin-source"]')

    await input.setValue('acme/market/notes')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.emitted('plugin')).toEqual([[plugin]])
    expect(wrapper.find('[data-testid="plugin-import-skills-zip"]').exists()).toBe(false)

    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe('Not found')
  })

  it('reads a ZIP archive as base64 and ignores an empty source', async () => {
    zipMock.mockResolvedValue(skills)
    const wrapper = mount(PluginSourceImport, { props: { kind: 'skills' } })

    await wrapper.get('form').trigger('submit')
    expect(skillsMock).not.toHaveBeenCalled()
    const input = wrapper.get('[data-testid="plugin-import-skills-zip-input"]')
    const file = new File([new Uint8Array([80, 75, 3, 4])], 'skills.zip')
    Object.defineProperty(input.element, 'files', { value: [file] })
    await input.trigger('change')
    await flushPromises()

    expect(zipMock).toHaveBeenCalledWith(btoa('PK\u0003\u0004'))
    expect(wrapper.emitted('skills')).toEqual([[skills]])
    const buttons = wrapper.findAll('button')
    await buttons[buttons.length - 1]?.trigger('click')
    expect(wrapper.emitted('cancel')).toHaveLength(1)
  })
})
