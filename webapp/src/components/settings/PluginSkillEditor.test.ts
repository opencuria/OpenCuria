import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { uploadSkillFile } from '@/services/plugins.api'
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

vi.mock('@/services/plugins.api', () => ({ uploadSkillFile: vi.fn() }))

function mountFolder(skill: PluginSkillForm) {
  const wrapper = mount(PluginSkillEditor, {
    props: {
      modelValue: skill,
      open: true,
      index: 0,
      errors: [],
      'onUpdate:modelValue': (value: PluginSkillForm) => {
        void wrapper.setProps({ modelValue: value })
      },
    },
  })
  return wrapper
}

describe('PluginSkillEditor files', () => {
  const file = { path: 'scripts/run.py', sha256: 'a'.repeat(64), size: 2048, executable: true }

  it('lists the folder with its source, license and removes a file', async () => {
    const wrapper = mountFolder({
      ...emptySkillForm(),
      uid: 'u1',
      files: [file],
      meta: {
        license: 'Apache-2.0',
        compatibility: 'Python 3.11',
        metadata: {},
        allowedTools: '',
        sourceUrl: 'https://github.com/a/b/tree/c/pdf',
      },
    })

    expect(wrapper.get('[data-testid="plugin-skill-source-0"]').text()).toContain(
      'not reviewed by OpenCuria',
    )
    expect(wrapper.text()).toContain('License: Apache-2.0 · Python 3.11')
    expect(wrapper.get('[data-testid="plugin-skill-files-0"]').text()).toContain('2.0 KB')
    await wrapper.get('[aria-label="Remove scripts/run.py"]').trigger('click')
    expect(wrapper.props('modelValue').files).toEqual([])
  })

  it('uploads picked files into the folder and reports a failed upload', async () => {
    vi.mocked(uploadSkillFile)
      .mockResolvedValueOnce({ sha256: 'b'.repeat(64), size: 2 })
      .mockRejectedValueOnce(new Error('The file is too large'))
    const wrapper = mountFolder({ ...emptySkillForm(), uid: 'u1', files: [file] })
    const input = wrapper.get('[data-testid="plugin-skill-file-input-0"]')
    const pick = async (name: string) => {
      Object.defineProperty(input.element, 'files', {
        configurable: true,
        value: [new File(['hi'], name)],
      })
      await input.trigger('change')
      await flushPromises()
    }

    await pick('scripts/run.py')
    expect(wrapper.props('modelValue').files?.map((item) => item.sha256)).toEqual(['b'.repeat(64)])
    await pick('big.bin')
    expect(wrapper.get('[role="alert"]').text()).toBe('The file is too large')
  })
})
