import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import WorkspaceSharedMark from './WorkspaceSharedMark.vue'

describe('WorkspaceSharedMark', () => {
  it('names the owner of a workspace shared with the user', () => {
    const wrapper = mount(WorkspaceSharedMark, {
      props: { workspace: { access: 'use', owner_label: 'Ada' } },
    })
    const mark = wrapper.get('[data-testid="workspace-shared-mark"]')
    expect(mark.attributes('title')).toBe('Shared by Ada')
    expect(mark.text()).toBe('Shared by Ada')
  })

  it('marks nothing on the user own workspaces', () => {
    const wrapper = mount(WorkspaceSharedMark, {
      props: { workspace: { access: 'owner', owner_label: 'Ada' } },
    })
    expect(wrapper.find('[data-testid="workspace-shared-mark"]').exists()).toBe(false)
  })
})
