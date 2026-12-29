import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import HarnessSkillPills from './HarnessSkillPills.vue'

describe('HarnessSkillPills', () => {
  it('shows one pill per skill in the given order', () => {
    const wrapper = mount(HarnessSkillPills, {
      props: {
        skills: [
          { id: 'b', name: 'Code review' },
          { id: 'a', name: 'Release checklist' },
        ],
      },
    })
    expect(
      wrapper.findAll('[data-testid="message-skill-pill"]').map((pill) => pill.text()),
    ).toEqual(['Code review', 'Release checklist'])
  })

  it('takes no space without skills', () => {
    const wrapper = mount(HarnessSkillPills, { props: { skills: [] } })
    expect(wrapper.find('[data-testid="message-skills"]').exists()).toBe(false)
  })
})
