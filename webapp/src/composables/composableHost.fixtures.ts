import { mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h, type Component } from 'vue'

/** A component that runs `setup` (composable calls) and renders `child`, if any. */
export function composableHost(setup: () => void, child?: Component): Component {
  return defineComponent({
    setup() {
      setup()
      return () => (child ? h(child) : null)
    },
  })
}

/** Mounts a host that calls `use` and returns what it returned. */
export function mountComposable<T>(use: () => T): { result: T; wrapper: VueWrapper } {
  let result!: T
  const wrapper = mount(
    composableHost(() => {
      result = use()
    }),
  )
  return { result, wrapper }
}
