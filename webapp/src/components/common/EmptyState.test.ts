import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { Inbox } from '@lucide/vue'

import EmptyState from './EmptyState.vue'

describe('EmptyState', () => {
  it('shows the title alone when nothing else is given', () => {
    const wrapper = mount(EmptyState, { props: { title: 'No chats yet' } })
    expect(wrapper.text()).toBe('No chats yet')
    expect(wrapper.find('svg').exists()).toBe(false)
    expect(wrapper.findAll('p')).toHaveLength(1)
    expect(wrapper.find('.mt-5').exists()).toBe(false)
  })

  it('adds the icon, description and action', () => {
    const wrapper = mount(EmptyState, {
      props: { title: 'No chats yet', description: 'Start one below.', icon: Inbox, class: 'h-64' },
      slots: { action: '<button>New chat</button>' },
    })
    expect(wrapper.find('svg').exists()).toBe(true)
    expect(wrapper.text()).toContain('Start one below.')
    expect(wrapper.get('.mt-5 button').text()).toBe('New chat')
    expect(wrapper.classes()).toContain('h-64')
  })
})
