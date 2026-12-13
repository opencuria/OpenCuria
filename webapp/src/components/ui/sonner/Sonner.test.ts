import { afterEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount, mount } from '@vue/test-utils'
import { Toaster } from 'vue-sonner'

import Sonner from './Sonner.vue'

enableAutoUnmount(afterEach)

describe('Sonner', () => {
  it('hands its props, rounded toasts and undeclared props to the vue-sonner Toaster', () => {
    const wrapper = mount(Sonner, {
      props: { theme: 'dark', closeButton: true, toastOptions: { duration: 3000 } },
      attrs: { position: 'top-center' },
    })

    expect(wrapper.findComponent(Toaster).props()).toMatchObject({
      theme: 'dark',
      closeButton: true,
      position: 'top-center',
      invert: false,
      richColors: false,
      toastOptions: { duration: 3000, classes: { toast: 'rounded-2xl' } },
    })
  })
})
