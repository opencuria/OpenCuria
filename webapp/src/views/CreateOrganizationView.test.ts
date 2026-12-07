import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import { useAuthStore } from '@/stores/auth'
import CreateOrganizationView from './CreateOrganizationView.vue'
import { signInRouter } from './viewRouter.fixtures'

async function mountView() {
  const router = await signInRouter('/create-organization')
  const wrapper = mount(CreateOrganizationView, {
    global: { plugins: [router], stubs: { OpenCuriaLogo: true } },
  })
  return { router, wrapper }
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('CreateOrganizationView', () => {
  it('creates the organization with a trimmed name and opens the app', async () => {
    const create = vi.spyOn(useAuthStore(), 'createOrganization').mockResolvedValue(true)
    const { router, wrapper } = await mountView()
    await wrapper.get('#orgName').setValue('  Acme  ')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(create).toHaveBeenCalledWith('Acme')
    expect(router.currentRoute.value.path).toBe('/')
  })

  it('asks for a name and reports a refused creation', async () => {
    const create = vi.spyOn(useAuthStore(), 'createOrganization').mockResolvedValue(false)
    const { router, wrapper } = await mountView()
    await wrapper.get('#orgName').setValue('   ')
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('Please provide an organization name.')
    expect(create).not.toHaveBeenCalled()
    await wrapper.get('#orgName').setValue('Taken')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('Failed to create organization.')
    expect(router.currentRoute.value.path).toBe('/create-organization')
  })
})
