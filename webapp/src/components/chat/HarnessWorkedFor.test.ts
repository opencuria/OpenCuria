import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import HarnessWorkedFor from './HarnessWorkedFor.vue'

function mountRow(elapsedLabel: string) {
  return mount(HarnessWorkedFor, {
    props: { elapsedLabel },
    slots: { default: '<p data-testid="work">Read 3 files</p>' },
  })
}

describe('HarnessWorkedFor', () => {
  it('names the elapsed time when it is known', () => {
    expect(mountRow('2m 5s').get('[data-testid="harness-worked-for-label"]').text()).toBe(
      'Worked for 2m 5s',
    )
    expect(mountRow('').get('[data-testid="harness-worked-for-label"]').text()).toBe('Worked')
  })

  it('reveals the work only when expanded', async () => {
    const wrapper = mountRow('1s')
    expect(wrapper.find('[data-testid="work"]').exists()).toBe(false)
    await wrapper.get('[data-slot="collapsible-trigger"]').trigger('click')
    expect(wrapper.get('[data-testid="work"]').text()).toBe('Read 3 files')
  })
})
