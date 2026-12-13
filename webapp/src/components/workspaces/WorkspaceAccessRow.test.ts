import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { WorkspaceSelectionSummary } from '@opencuria/chat-core/workspaceConfiguration'

import WorkspaceAccessRow from './WorkspaceAccessRow.vue'

function mountRow(summary: WorkspaceSelectionSummary | null, disabled = false) {
  return mount(WorkspaceAccessRow, { props: { summary, disabled } })
}

describe('WorkspaceAccessRow', () => {
  it('summarises the selection and opens it', async () => {
    const wrapper = mountRow({ text: 'GitHub tools · 1 credential', issue: null })
    const row = wrapper.get('[data-testid="edit-workspace-access"]')
    expect(row.text()).toContain('GitHub tools · 1 credential')
    expect(row.classes()).not.toContain('border-destructive/40')
    await row.trigger('click')
    expect(wrapper.emitted('open')).toHaveLength(1)
  })

  it('stresses what blocks saving and waits while loading', () => {
    const blocked = mountRow({ text: 'GitHub tools', issue: 'Missing GitHub credential' })
    expect(blocked.text()).toContain('Missing GitHub credential')
    expect(blocked.text()).not.toContain('GitHub tools ')
    expect(blocked.get('button').classes()).toContain('border-destructive/40')
    expect(mountRow(null).text()).toContain('Loading…')
    expect(mountRow(null, true).get('button').attributes('disabled')).toBeDefined()
  })
})
