import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ImageRecipeAdvanced from './ImageRecipeAdvanced.vue'

function mountAdvanced(envValid = true, open = false) {
  const wrapper = mount(ImageRecipeAdvanced, {
    props: {
      envValid,
      initScriptHint: 'apt-get install -y jq',
      open,
      envVars: 'A=1',
      initScript: '',
      'onUpdate:open': (value: boolean) => wrapper.setProps({ open: value }),
      'onUpdate:envVars': (value: string) => wrapper.setProps({ envVars: value }),
      'onUpdate:initScript': (value: string) => wrapper.setProps({ initScript: value }),
    },
  })
  return wrapper
}

describe('ImageRecipeAdvanced', () => {
  it('opens to edit environment variables and the init script', async () => {
    const wrapper = mountAdvanced()
    expect(wrapper.find('#image-definition-env').exists()).toBe(false)
    await wrapper.get('[data-testid="image-definition-advanced"]').trigger('click')
    expect(wrapper.props('open')).toBe(true)
    await wrapper.get('#image-definition-env').setValue('A=1\nB=2')
    await wrapper.get('#image-definition-script').setValue('make setup')
    expect(wrapper.props('envVars')).toBe('A=1\nB=2')
    expect(wrapper.props('initScript')).toBe('make setup')
    expect(wrapper.get('#image-definition-script').attributes('placeholder')).toBe(
      'apt-get install -y jq',
    )
    expect(wrapper.text()).not.toContain('One KEY=value per line.')
  })

  it('flags malformed environment variables', async () => {
    const wrapper = mountAdvanced(false, true)
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).toContain('One KEY=value per line.')
    expect(wrapper.get('#image-definition-env').attributes('aria-invalid')).toBe('true')
  })
})
