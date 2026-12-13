/** Element lookups for component tests that fail the test when nothing matches. */
import type { DOMWrapper } from '@vue/test-utils'
import { assert } from 'vitest'

interface ButtonQueries {
  findAll(selector: 'button'): DOMWrapper<HTMLButtonElement>[]
}

/** The first button whose trimmed text is `label`. */
export function buttonNamed(wrapper: ButtonQueries, label: string): DOMWrapper<HTMLButtonElement> {
  const button = wrapper.findAll('button').find((candidate) => candidate.text() === label)
  assert.exists(button, `No button named ${label}`)
  return button
}

/** The first element in the document (teleported content included) matching `selector`. */
export function documentElement(selector: string): HTMLElement {
  const element = document.querySelector<HTMLElement>(selector)
  assert.exists(element, `No element matches ${selector}`)
  return element
}

/** `value`, failing the test when it is null or undefined. */
export function present<T>(value: T | null | undefined, what = 'value'): T {
  assert.exists(value, `Missing ${what}`)
  return value
}

/** The item at `index`, failing the test when the list is shorter. */
export function nth<T>(items: readonly T[], index: number): T {
  return present(items[index], `item ${String(index)} of ${String(items.length)}`)
}
