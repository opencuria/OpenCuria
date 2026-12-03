/** Typed function refs for template elements whose ref lives in a composable. */
import type { ComponentPublicInstance, Ref } from 'vue'

/** Function ref that keeps `target` on the rendered element of type `kind`. */
export function elementRef<T extends Element>(
  target: Ref<T | null>,
  kind: abstract new () => T,
): (element: Element | ComponentPublicInstance | null) => void {
  return (element) => {
    target.value = element instanceof kind ? element : null
  }
}
