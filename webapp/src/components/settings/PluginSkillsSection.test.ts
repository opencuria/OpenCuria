import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

import PluginSkillsSection from './PluginSkillsSection.vue'
import type { PluginSkillForm } from '@opencuria/chat-core/pluginForms'
import type { SkillImport } from '@opencuria/chat-core/plugins'

vi.mock('@/services/plugins.api', () => ({
  importSkills: vi.fn(),
  importSkillsZip: vi.fn(),
  importPlugin: vi.fn(),
  uploadSkillFile: vi.fn(),
}))

const existing: PluginSkillForm = {
  uid: 's1',
  id: 'id-1',
  name: 'PDF',
  description: 'old',
  body: 'old body',
}

function mountSection(skills: PluginSkillForm[] = [existing]) {
  const wrapper = mount(PluginSkillsSection, {
    props: {
      modelValue: skills,
      expanded: [],
      errors: [],
      'onUpdate:modelValue': (value: PluginSkillForm[]) => {
        void wrapper.setProps({ modelValue: value })
      },
      'onUpdate:expanded': (value: string[]) => {
        void wrapper.setProps({ expanded: value })
      },
    },
  })
  return wrapper
}

describe('PluginSkillsSection', () => {
  it('adds an open skill and removes one', async () => {
    const wrapper = mountSection()

    await wrapper.get('[data-testid="plugin-add-skill"]').trigger('click')
    const [, added] = wrapper.props('modelValue')
    expect(wrapper.props('expanded')).toEqual([added?.uid])
    await wrapper.get('[data-testid="plugin-remove-skill-0"]').trigger('click')
    expect(wrapper.props('modelValue').map((skill) => skill.uid)).toEqual([added?.uid])
  })

  it('merges imported skills, keeps ids by name and passes the notices on', async () => {
    const wrapper = mountSection()
    await wrapper.get('[data-testid="plugin-import-skills"]').trigger('click')
    const imported: SkillImport = {
      skills: [
        {
          name: 'pdf',
          description: 'new',
          body: 'new body',
          license: 'Apache-2.0',
          compatibility: '',
          metadata: {},
          allowed_tools: '',
          source_url: 'https://github.com/a/b/tree/c/pdf',
          files: [{ path: 'scripts/run.py', sha256: 'a'.repeat(64), size: 3, executable: true }],
        },
      ],
      notices: ['left out x'],
    }

    wrapper.getComponent({ name: 'PluginSourceImport' }).vm.$emit('skills', imported)
    await wrapper.vm.$nextTick()

    const [skill] = wrapper.props('modelValue')
    expect(skill).toMatchObject({ id: 'id-1', description: 'new', body: 'new body' })
    expect(skill?.files).toHaveLength(1)
    expect(wrapper.props('expanded')).toEqual([skill?.uid])
    expect(wrapper.emitted('notices')).toEqual([[['left out x']]])
    expect(wrapper.find('[data-testid="plugin-import-skills-panel"]').exists()).toBe(false)
  })
})
