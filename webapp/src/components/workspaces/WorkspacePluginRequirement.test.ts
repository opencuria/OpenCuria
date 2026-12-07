import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { buildCredential } from '@opencuria/client/types/credentials.fixtures'

import { secretRequirement } from '@/components/settings/PluginEditorDialog.fixtures'
import { selectStubs } from '@/components/ui/stubs.fixtures'
import WorkspacePluginRequirement from './WorkspacePluginRequirement.vue'
import type { RequirementView } from './workspacePluginRequirementView'

const NONE = '__none__'
const TOKEN = buildCredential({ id: 'c1', name: 'My token' })

function view(overrides: Partial<RequirementView> = {}): RequirementView {
  return {
    requirement: secretRequirement('token', 'svc-gh', null),
    missing: false,
    choices: [],
    attachedId: null,
    disconnected: [],
    ...overrides,
  }
}

function mountRequirement(requirement: RequirementView, disabled = false) {
  return mount(WorkspacePluginRequirement, {
    props: { view: requirement, disabled, none: NONE },
    global: { stubs: selectStubs },
  })
}

function button(wrapper: ReturnType<typeof mountRequirement>, text: string) {
  return wrapper.findAll('button').find((candidate) => candidate.text().includes(text))
}

describe('WorkspacePluginRequirement', () => {
  it('names a credential the plugin fixes', () => {
    const wrapper = mountRequirement(
      view({ requirement: secretRequirement('token', 'svc', 'c9', 'Team key') }),
    )
    expect(wrapper.text()).toContain('Uses “Team key”')
    expect(wrapper.find('button').exists()).toBe(false)
  })

  it('chooses one of the service credentials, None only when optional', () => {
    const required = mountRequirement(view({ choices: [TOKEN], attachedId: 'c1' }))
    const select = required.getComponent(selectStubs.Select)
    expect(select.props('modelValue')).toBe('c1')
    expect(required.findAll('.option').map((option) => option.text())).toEqual(['My token'])
    select.vm.$emit('update:modelValue', 'c1')
    expect(required.emitted('choose')).toEqual([['c1']])

    const optional = mountRequirement(
      view({
        requirement: { ...secretRequirement('token', 'svc', null), required: false },
        choices: [TOKEN],
      }),
    )
    expect(optional.text()).toContain('· optional')
    expect(optional.findAll('.option').map((option) => option.attributes('data-value'))).toEqual([
      NONE,
      'c1',
    ])
  })

  it('offers to add a missing credential prominently', async () => {
    const wrapper = mountRequirement(view({ missing: true }))
    expect(wrapper.find('svg.text-destructive').exists()).toBe(true)
    const add = button(wrapper, 'Add credential')
    await add?.trigger('click')
    expect(wrapper.emitted('add')).toEqual([['svc-gh']])
  })

  it('reconnects own OAuth credentials and names others that need their owner', async () => {
    const mine = buildCredential({ id: 'o1', name: 'My OAuth' })
    const theirs = buildCredential({ id: 'o2', name: 'Team OAuth' })
    const wrapper = mountRequirement(
      view({
        disconnected: [
          { credential: mine, manageable: true },
          { credential: theirs, manageable: false },
        ],
      }),
    )
    await button(wrapper, 'Reconnect My OAuth')?.trigger('click')
    expect(wrapper.emitted('reconnect')).toEqual([['o1']])
    expect(wrapper.text()).toContain('Team OAuth needs its owner to reconnect')
  })

  it('locks every control while disabled', () => {
    const wrapper = mountRequirement(view({ choices: [TOKEN] }), true)
    expect(wrapper.getComponent(selectStubs.Select).props('disabled')).toBe(true)
    expect(
      wrapper.get('[aria-label="Add TOKEN (Playwright) credential"]').attributes('disabled'),
    ).toBeDefined()
  })
})
