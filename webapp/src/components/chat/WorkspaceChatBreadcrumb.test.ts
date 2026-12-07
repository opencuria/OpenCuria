import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import WorkspaceChatBreadcrumb from './WorkspaceChatBreadcrumb.vue'

const stubs = {
  ...dropdownMenuStubs,
  DropdownMenuItem: {
    inheritAttrs: false,
    emits: ['select'],
    template: '<button type="button" v-bind="$attrs" @click="$emit(\'select\')"><slot /></button>',
  },
}

/** Sessions s0 → s{count-1}; the last one is the open chat. */
function lineage(count: number, titles: string[] = []) {
  return Array.from({ length: count }, (_, index) =>
    buildHarnessSession({
      id: `s${String(index)}`,
      title: titles[index] ?? `Chat ${String(index)}`,
    }),
  )
}

function mountCrumbs(sessions: ReturnType<typeof lineage>) {
  return mount(WorkspaceChatBreadcrumb, { props: { lineage: sessions }, global: { stubs } })
}

function crumbIds(wrapper: ReturnType<typeof mountCrumbs>, testId: string): (string | undefined)[] {
  return wrapper
    .findAll(`[data-testid="workspace-chat-header-breadcrumb-${testId}"]`)
    .map((crumb) => crumb.attributes('data-session-id'))
}

describe('WorkspaceChatBreadcrumb', () => {
  it('lists every ancestor of a shallow chat but never the open chat', () => {
    expect(mountCrumbs(lineage(1)).find('button').exists()).toBe(false)
    const wrapper = mountCrumbs(lineage(3, ['Root', '  ']))
    expect(crumbIds(wrapper, 'item')).toEqual(['s0', 's1'])
    expect(wrapper.findAll('button').map((crumb) => crumb.text())).toEqual(['Root', 'Chat'])
    expect(wrapper.find('[data-testid="workspace-chat-header-breadcrumb-overflow"]').exists()).toBe(
      false,
    )
  })

  it('folds the middle of a deep chain into an overflow menu', async () => {
    const three = mountCrumbs(lineage(4))
    expect(crumbIds(three, 'item')).toEqual(['s0', 's2'])
    expect(crumbIds(three, 'overflow-item')).toEqual(['s1'])
    const wrapper = mountCrumbs(lineage(5))
    expect(crumbIds(wrapper, 'item')).toEqual(['s0', 's3'])
    expect(crumbIds(wrapper, 'overflow-item')).toEqual(['s1', 's2'])
    await wrapper.get('[data-session-id="s2"]').trigger('click')
    await wrapper.get('[data-session-id="s0"]').trigger('click')
    expect(wrapper.emitted('open-session')).toEqual([['s2'], ['s0']])
  })
})
