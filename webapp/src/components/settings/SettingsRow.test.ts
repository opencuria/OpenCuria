import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import SettingsRow from './SettingsRow.vue'

describe('SettingsRow', () => {
  it('renders only the slots it is given', () => {
    const bare = mount(SettingsRow, { slots: { default: 'Body' } })
    expect(bare.text()).toBe('Body')
    expect(bare.findAll('.shrink-0')).toHaveLength(0)
  })

  it('frames the icon unless bare and indents the detail under a framed icon', () => {
    const framed = mount(SettingsRow, {
      props: { iconClass: 'bg-success/10' },
      slots: {
        icon: '<svg />',
        default: 'Body',
        badges: '<b>Online</b>',
        actions: '<button>Edit</button>',
        detail: '<p>Detail</p>',
      },
    })
    expect(framed.get('svg').element.parentElement?.className).toContain('bg-success/10')
    expect(framed.text()).toContain('Online')
    expect(framed.text()).toContain('Edit')
    expect(framed.get('.mt-3').classes()).toContain('pl-12')
    const bare = mount(SettingsRow, {
      props: { bareIcon: true },
      slots: { icon: '<svg />', detail: '<p>Detail</p>' },
    })
    expect(bare.get('svg').element.parentElement?.className).toBe('shrink-0')
    expect(bare.get('.mt-3').classes()).not.toContain('pl-12')
  })
})
