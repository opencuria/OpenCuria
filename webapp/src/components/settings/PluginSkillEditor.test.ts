import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { emptySkillForm, type PluginSkillForm } from '@opencuria/chat-core/pluginForms'

import PluginSkillEditor from './PluginSkillEditor.vue'

function mountEditor(errors: string[] = [], open = true) {
  const skill: PluginSkillForm = { ...emptySkillForm(), uid: 'u1' }
  const wrapper = mount(PluginSkillEditor, {
    props: {
      index: 0,
      errors,
      modelValue: skill,
      open,
      'onUpdate:modelValue': (value: PluginSkillForm) => wrapper.setProps({ modelValue: value }),
      'onUpdate:open': (value: boolean) => wrapper.setProps({ open: value }),
    },
  })
  return wrapper
}

describe('PluginSkillEditor', () => {
  it('edits name, description and instructions of the skill', async () => {
    const wrapper = mountEditor()
    expect(wrapper.text()).toContain('New skill')
    await wrapper.get('#skill-name-u1').setValue('Lint rules')
    await wrapper.get('#skill-description-u1').setValue('When code changes')
    await wrapper.get('#skill-body-u1').setValue('Run the linter.')
    expect(wrapper.props('modelValue')).toMatchObject({
      name: 'Lint rules',
      description: 'When code changes',
      body: 'Run the linter.',
    })
    expect(wrapper.text()).toContain('Lint rules')
  })

  it('fills name and description from a pasted SKILL.md', async () => {
    const wrapper = mountEditor()
    await wrapper
      .get('#skill-body-u1')
      .setValue('---\nname: release-notes\ndescription: Write release notes\n---\n# Steps')
    expect(wrapper.props('modelValue')).toMatchObject({
      name: 'Release notes',
      description: 'Write release notes',
      body: '# Steps',
    })
  })

  it('flags a collapsed skill with errors and removes it', async () => {
    const wrapper = mountEditor(['Name required'], false)
    expect(wrapper.get('[data-testid="plugin-skill-0"]').classes()).toContain(
      'border-destructive/40',
    )
    await wrapper.get('[data-testid="plugin-remove-skill-0"]').trigger('click')
    expect(wrapper.emitted('remove')).toHaveLength(1)
    const open = mountEditor(['Name required'], true)
    expect(open.get('[data-testid="plugin-skill-0"]').classes()).not.toContain(
      'border-destructive/40',
    )
    expect(open.get('ul').text()).toBe('Name required')
  })
})
