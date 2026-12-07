import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'

import RunnerList from './RunnerList.vue'

const RunnerCardStub = {
  name: 'RunnerCard',
  props: ['runner'],
  emits: ['select'],
  template: '<button class="card" @click="$emit(\'select\')">{{ runner.name }}</button>',
}

function mountList(runners: ReturnType<typeof buildRunner>[]) {
  return mount(RunnerList, {
    props: { runners },
    global: { stubs: { RunnerCard: RunnerCardStub } },
  })
}

describe('RunnerList', () => {
  it('lists the runners and selects one', async () => {
    const second = buildRunner({ id: 'r2', name: 'Second' })
    const wrapper = mountList([buildRunner({ id: 'r1', name: 'First' }), second])
    expect(wrapper.findAll('.card').map((card) => card.text())).toEqual(['First', 'Second'])
    await wrapper.findAll('.card')[1]?.trigger('click')
    expect(wrapper.emitted('select')).toEqual([[second]])
  })

  it('invites registering the first runner', () => {
    expect(mountList([]).text()).toContain('No runners registered')
  })
})
