import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import PluginIcon from './PluginIcon.vue'

describe('PluginIcon', () => {
  it('loads the logo from our own API and falls back to the initial', async () => {
    const wrapper = mount(PluginIcon, {
      props: { plugin: { name: 'notion', icon_url: '/plugins/icons/abc/' }, size: 'xl' },
    })
    const img = wrapper.get('img')
    expect(img.attributes('src')).toBe('/api/v1/plugins/icons/abc/')
    expect(img.attributes('referrerpolicy')).toBe('no-referrer')
    expect(wrapper.classes()).toEqual(expect.arrayContaining(['size-16', 'p-2']))

    await img.trigger('error')
    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.text()).toBe('N')

    await wrapper.setProps({ plugin: { name: 'notion', icon_url: '/plugins/icons/def/' } })
    expect(wrapper.get('img').attributes('src')).toBe('/api/v1/plugins/icons/def/')
  })

  it('draws the initial for plugins without an icon', () => {
    const wrapper = mount(PluginIcon, {
      props: { plugin: { name: 'acme tools', icon_url: null }, size: 'sm' },
    })
    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.text()).toBe('A')
    expect(wrapper.classes()).toContain('size-8')
    expect(
      mount(PluginIcon, { props: { plugin: { name: 'x', icon_url: null } } }).classes(),
    ).toContain('size-10')
    expect(
      mount(PluginIcon, { props: { plugin: { name: 'x', icon_url: null }, size: 'lg' } }).classes(),
    ).toContain('size-12')
  })
})
