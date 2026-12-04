/** Mounting for the tests of what the shadcn-vue wrappers hand to their library part. */
import { mount, type VueWrapper } from '@vue/test-utils'
import { nextTick, type Component } from 'vue'

/** `template` over `components`, attached to the document (portals included) after one tick. */
export async function mountInDocument(
  components: Record<string, Component>,
  template: string,
): Promise<VueWrapper> {
  const wrapper = mount({ components, template }, { attachTo: document.body })
  await nextTick()
  return wrapper
}
