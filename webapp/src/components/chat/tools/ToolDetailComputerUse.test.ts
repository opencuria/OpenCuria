import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ToolDetailComputerUse from './ToolDetailComputerUse.vue'
import { makePart } from './toolDetails.fixtures'

describe('ToolDetailComputerUse', () => {
  it('shows the step title and hides the output of a successful step', () => {
    const wrapper = mount(ToolDetailComputerUse, {
      props: {
        part: makePart({
          tool: 'computer_use',
          input: { arguments: '{"title":"Open the settings"}' },
          output: 'clicked',
        }),
      },
    })
    expect(wrapper.text()).toBe('Open the settings')
  })

  it('shows the error output of a failed step', () => {
    const wrapper = mount(ToolDetailComputerUse, {
      props: { part: makePart({ tool: 'computer_use', state: 'error', output: 'No window' }) },
    })
    expect(wrapper.find('p').text()).toBe('Computer Use')
    expect(wrapper.get('pre').text()).toBe('No window')
  })
})
