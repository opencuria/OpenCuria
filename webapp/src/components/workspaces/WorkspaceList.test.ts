import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

import WorkspaceList from './WorkspaceList.vue'

const CardStub = {
  name: 'WorkspaceCard',
  props: ['workspace', 'showResourceWarning'],
  template: '<button class="card">{{ workspace.name }}</button>',
}

const WORKSPACES = [
  buildWorkspace({ id: 'a', name: 'Alpha' }),
  buildWorkspace({ id: 'b', name: 'Beta' }),
]

describe('WorkspaceList', () => {
  it('lists workspaces with their warnings and selects one', async () => {
    const wrapper = mount(WorkspaceList, {
      props: { workspaces: WORKSPACES, warningWorkspaceIds: { b: true } },
      global: { stubs: { WorkspaceCard: CardStub } },
    })
    const cards = wrapper.findAllComponents(CardStub)
    expect(cards.map((card) => card.props('showResourceWarning'))).toEqual([false, true])
    await cards[1]?.trigger('click')
    expect(wrapper.emitted('select')).toEqual([[WORKSPACES[1]]])
  })

  it('warns only about running workspaces, not from the last sample of a stopped one', () => {
    const workspaces = [
      buildWorkspace({ id: 'running', status: 'running' }),
      buildWorkspace({ id: 'stopped', status: 'stopped' }),
      buildWorkspace({ id: 'creating', status: 'creating' }),
    ]
    const wrapper = mount(WorkspaceList, {
      props: { workspaces, warningWorkspaceIds: { running: true, stopped: true, creating: true } },
      global: { stubs: { WorkspaceCard: CardStub } },
    })
    const cards = wrapper.findAllComponents(CardStub)
    expect(cards.map((card) => card.props('showResourceWarning'))).toEqual([true, false, false])
  })

  it('renders per-workspace actions only when given', () => {
    const plain = mount(WorkspaceList, {
      props: { workspaces: WORKSPACES },
      global: { stubs: { WorkspaceCard: CardStub } },
    })
    expect(plain.find('.justify-end').exists()).toBe(false)
    const withActions = mount(WorkspaceList, {
      props: { workspaces: WORKSPACES },
      slots: { actions: '<template #actions="{ workspace }"><i>{{ workspace.id }}</i></template>' },
      global: { stubs: { WorkspaceCard: CardStub } },
    })
    expect(withActions.findAll('i').map((action) => action.text())).toEqual(['a', 'b'])
  })
})
