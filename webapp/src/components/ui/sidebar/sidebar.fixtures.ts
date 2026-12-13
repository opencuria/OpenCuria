/** Mounts sidebar parts inside a real SidebarProvider, on a desktop or a phone. */
import { defineComponent, type Component } from 'vue'
import { mount } from '@vue/test-utils'
import { vi } from 'vitest'
import SidebarProvider from './SidebarProvider.vue'

/** `matchMedia` for the provider's phone breakpoint; jsdom has none. */
export function emulatePhone(phone: boolean): void {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: phone,
    media: query,
    onchange: null,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
  }))
}

/** `template` (using `parts`) inside a provider that starts open unless `defaultOpen` is false. */
export function mountInProvider(
  template: string,
  parts: Record<string, Component>,
  providerProps: { defaultOpen?: boolean } = {},
  stubs: Record<string, Component> = {},
) {
  const Harness = defineComponent({
    components: { SidebarProvider, ...parts },
    setup: () => ({ providerProps }),
    template: `<SidebarProvider v-bind="providerProps">${template}</SidebarProvider>`,
  })
  return mount(Harness, { attachTo: document.body, global: { stubs } })
}
