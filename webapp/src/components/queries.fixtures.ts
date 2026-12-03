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
