import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import HarnessMessageFooter from './HarnessMessageFooter.vue'

function mountFooter(props: Partial<InstanceType<typeof HarnessMessageFooter>['$props']> = {}) {
  return mount(HarnessMessageFooter, {
    props: { copyLabel: 'answer', copyText: 'Answer', ...props },
  })
}

describe('HarnessMessageFooter', () => {

  it('opens complete metadata on click for touch users', async () => {
    const wrapper = mountFooter({ metadata: 'Model · High · 1,204 in' })
    await wrapper.get('[data-testid="harness-message-usage"]').trigger('click')
    const popover = wrapper.findComponent({ name: 'Popover' })
    expect(popover.emitted('update:open')).toEqual([[true]])
    wrapper.unmount()
  })

  it('right-aligns user actions and emits edit independently of fork', async () => {
    const wrapper = mountFooter({ copyLabel: 'message', align: 'end', editable: true })
    expect(wrapper.get('[data-testid="message-footer"]').classes()).toContain('justify-end')
    expect(wrapper.find('[data-testid="message-fork"]').exists()).toBe(false)
    await wrapper.get('[data-testid="message-edit"]').trigger('click')
    expect(wrapper.emitted('edit')).toEqual([[]])
  })
})
