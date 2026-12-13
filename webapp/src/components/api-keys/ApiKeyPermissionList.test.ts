import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { ApiKeyPermission } from '@opencuria/client/types/credentials'

import ApiKeyPermissionList from './ApiKeyPermissionList.vue'

const PERMISSIONS: ApiKeyPermission[] = [
  { group: 'Workspaces', value: 'workspaces:read', label: 'Read', description: 'List workspaces' },
  { group: 'Chats', value: 'chats:write', label: 'Write', description: 'Start chats' },
  {
    group: 'Workspaces',
    value: 'workspaces:write',
    label: 'Write',
    description: 'Change workspaces',
  },
]

function mountList(selected: string[], props: { detailed?: boolean; keepOne?: boolean } = {}) {
  const wrapper = mount(ApiKeyPermissionList, {
    props: {
      permissions: PERMISSIONS,
      selected,
      'onUpdate:selected': (value: string[]) => wrapper.setProps({ selected: value }),
      ...props,
    },
  })
  return wrapper
}

function checkbox(wrapper: ReturnType<typeof mountList>, value: string) {
  const label = wrapper.findAll('label').find((candidate) => candidate.text().includes(value))
  if (!label) throw new Error(`no permission ${value}`)
  return label.find('[role="checkbox"]')
}

describe('ApiKeyPermissionList', () => {
  it('groups permissions in the order their groups first appear', () => {
    const wrapper = mountList([])
    expect(wrapper.findAll('p.uppercase').map((group) => group.text())).toEqual([
      'Workspaces',
      'Chats',
    ])
    expect(wrapper.findAll('label').map((label) => label.text())).toEqual([
      'workspaces:read',
      'workspaces:write',
      'chats:write',
    ])
    expect(wrapper.text()).not.toContain('List workspaces')
    expect(mountList([], { detailed: true }).text()).toContain('List workspaces')
  })

  it('adds and removes permissions', async () => {
    const wrapper = mountList(['workspaces:read'])
    await checkbox(wrapper, 'chats:write').trigger('click')
    expect(wrapper.props('selected')).toEqual(['workspaces:read', 'chats:write'])
    await checkbox(wrapper, 'workspaces:read').trigger('click')
    expect(wrapper.props('selected')).toEqual(['chats:write'])
  })

  it('keeps the last permission when an empty list would grant full access', async () => {
    const wrapper = mountList(['chats:write'], { keepOne: true })
    const last = checkbox(wrapper, 'chats:write')
    expect(last.attributes('disabled')).toBeDefined()
    expect(checkbox(wrapper, 'workspaces:read').attributes('disabled')).toBeUndefined()
    await last.trigger('click')
    expect(wrapper.props('selected')).toEqual(['chats:write'])

    const free = mountList(['chats:write'])
    expect(checkbox(free, 'chats:write').attributes('disabled')).toBeUndefined()
    await checkbox(free, 'chats:write').trigger('click')
    expect(free.props('selected')).toEqual([])
  })
})
