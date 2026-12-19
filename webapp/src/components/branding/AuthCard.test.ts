import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import AuthCard from './AuthCard.vue'

function mountCard(props: { title: string; description?: string | undefined }) {
  return mount(AuthCard, {
    props,
    slots: { default: '<form data-testid="slot">Form</form>' },
    global: { stubs: { OpenCuriaLogo: true } },
  })
}

describe('AuthCard', () => {
  it('shows the title, the description and the page content', () => {
    const wrapper = mountCard({ title: 'Join Acme', description: 'Ada invited you.' })

    expect(wrapper.text()).toContain('Join Acme')
    expect(wrapper.get('[data-testid="auth-card-description"]').text()).toBe('Ada invited you.')
    expect(wrapper.get('[data-testid="slot"]').text()).toBe('Form')
  })

  it('leaves the description out when there is none', () => {
    const wrapper = mountCard({ title: 'Reset your password', description: undefined })

    expect(wrapper.find('[data-testid="auth-card-description"]').exists()).toBe(false)
  })
})
