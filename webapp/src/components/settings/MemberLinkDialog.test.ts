import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import MemberLinkDialog from './MemberLinkDialog.vue'

const stubs = {
  ...dialogStubs,
  CopyButton: { props: ['text', 'label'], template: '<button class="copy">{{ text }}</button>' },
}

function mountDialog(url: string | null) {
  return mount(MemberLinkDialog, {
    props: { url, title: 'Invitation for pat@example.com', description: 'Send them this link.' },
    global: { stubs },
  })
}

describe('MemberLinkDialog', () => {
  it('shows the link to copy and closes with Done', async () => {
    const wrapper = mountDialog('https://oc.test/invite/abc')

    expect(wrapper.text()).toContain('Invitation for pat@example.com')
    expect(wrapper.text()).toContain('Send them this link.')
    expect(wrapper.get('[data-testid="member-link-url"]').text()).toBe('https://oc.test/invite/abc')
    expect(wrapper.get('.copy').text()).toBe('https://oc.test/invite/abc')
    await wrapper.get('[data-testid="member-link-done"]').trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('has nothing to copy without a link', () => {
    const wrapper = mountDialog(null)

    expect(wrapper.find('.copy').exists()).toBe(false)
  })
})
