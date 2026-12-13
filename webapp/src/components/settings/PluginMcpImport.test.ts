import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import PluginMcpImport from './PluginMcpImport.vue'

function mountImport(error: string | null = null) {
  const wrapper = mount(PluginMcpImport, {
    props: {
      error,
      modelValue: '',
      'onUpdate:modelValue': (value: string) => wrapper.setProps({ modelValue: value }),
    },
  })
  return wrapper
}

describe('PluginMcpImport', () => {
  it('adds servers once something is pasted', async () => {
    const wrapper = mountImport()
    const apply = wrapper.get('[data-testid="plugin-import-apply"]')
    expect(apply.attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="plugin-import-text"]').setValue('   ')
    expect(apply.attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="plugin-import-text"]').setValue('npx -y @acme/mcp')
    expect(wrapper.props('modelValue')).toBe('npx -y @acme/mcp')
    await apply.trigger('click')
    expect(wrapper.emitted('apply')).toHaveLength(1)
  })

  it('shows why the paste failed and cancels', async () => {
    const wrapper = mountImport('Not a server configuration')
    expect(wrapper.get('[role="alert"]').text()).toBe('Not a server configuration')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Cancel')
      ?.trigger('click')
    expect(wrapper.emitted('cancel')).toHaveLength(1)
    expect(mountImport().find('[role="alert"]').exists()).toBe(false)
  })
})
