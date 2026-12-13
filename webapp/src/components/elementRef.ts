/** Typed function refs for template elements whose ref lives elsewhere. */
import type { ComponentPublicInstance, Ref } from 'vue'

/**
 * Function ref that keeps `target` on the rendered element of type `kind`;
 * on a component it takes the component's root element.
 */
export function elementRef<T extends Element>(
  target: Ref<T | null>,
  kind: abstract new () => T,
): (element: Element | ComponentPublicInstance | null) => void {
  return (element) => {
    const node: unknown = element instanceof Element || element === null ? element : element.$el
    target.value = node instanceof kind ? node : null
  }
}
