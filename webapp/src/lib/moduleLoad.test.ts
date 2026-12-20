import { describe, expect, it } from 'vitest'
import { isModuleLoadFailure } from './moduleLoad'

describe('isModuleLoadFailure', () => {
  it.for([
    ['Chromium', new TypeError('Failed to fetch dynamically imported module: /assets/Page.js')],
    ['Firefox', new TypeError('error loading dynamically imported module: /assets/Page.js')],
    ['Safari', new TypeError('Importing a module script failed.')],
    ['Vite', new Error('Unable to preload CSS for /assets/Page.css')],
  ] as const)('recognizes code that did not load in %s', ([, error]) => {
    expect(isModuleLoadFailure(error)).toBe(true)
  })

  it.for([
    ['another error', new TypeError("Cannot read properties of undefined (reading 'id')")],
    ['a thrown message', 'Importing a module script failed.'],
    ['nothing', undefined],
  ] as const)('does not take %s for code that did not load', ([, error]) => {
    expect(isModuleLoadFailure(error)).toBe(false)
  })
})
