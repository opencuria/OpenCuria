import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import SettingsSection from './SettingsSection.vue'

describe('SettingsSection', () => {
  it('shows a header for a title, description or actions', () => {
    const full = mount(SettingsSection, {
      props: { title: 'Keys', description: 'Long-lived keys.' },
      slots: { default: '<p>Body</p>', actions: '<button>Add</button>' },
    })
    expect(full.get('h3').text()).toBe('Keys')
    expect(full.text()).toContain('Long-lived keys.')
    expect(full.get('button').text()).toBe('Add')
    const actionsOnly = mount(SettingsSection, { slots: { actions: '<button>Add</button>' } })
    expect(actionsOnly.find('h3').exists()).toBe(false)
    expect(actionsOnly.find('button').exists()).toBe(true)
  })

  it('has no header without title, description and actions', () => {
    const wrapper = mount(SettingsSection, { slots: { default: '<p>Body</p>' } })
    expect(wrapper.findAll('section > *')).toHaveLength(1)
  })
})
