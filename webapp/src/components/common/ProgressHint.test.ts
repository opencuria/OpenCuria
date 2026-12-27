import { expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ProgressHint from './ProgressHint.vue'

it('tells what a view waits for in a region that is there before its text', async () => {
  const wrapper = mount(ProgressHint, { props: { text: '' } })
  const region = wrapper.get('[role="status"]').element
  expect(wrapper.text()).toBe('')
  expect(wrapper.find('[data-testid="progress-hint"]').exists()).toBe(false)

  await wrapper.setProps({ text: 'Reconnecting…' })
  expect(wrapper.get('[data-testid="progress-hint"]').text()).toBe('Reconnecting…')
  // A screen reader follows a region it knows, not one that comes with its text.
  expect(wrapper.get('[role="status"]').element).toBe(region)
})
