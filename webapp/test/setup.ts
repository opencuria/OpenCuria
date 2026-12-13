/** Vitest setup: every test starts with empty browser storage. */
import { beforeEach } from 'vitest'
import { STORED, STORED_FAMILIES, removeStored, removeStoredFamily } from '@/lib/browserStorage'

// jsdom does no layout and lacks element APIs every browser offers.
const ELEMENT_GAPS: Record<string, (...args: never[]) => unknown> = {
  scrollIntoView: () => undefined,
  setPointerCapture: () => undefined,
  releasePointerCapture: () => undefined,
  hasPointerCapture: () => false,
}
if (typeof Element !== 'undefined') {
  for (const [name, value] of Object.entries(ELEMENT_GAPS)) {
    if (!(name in Element.prototype)) {
      Object.defineProperty(Element.prototype, name, { configurable: true, writable: true, value })
    }
  }
}

beforeEach(() => {
  // Tests in the node environment have no browser storage.
  if (typeof window === 'undefined') return
  for (const stored of Object.values(STORED)) removeStored(stored)
  for (const family of Object.values(STORED_FAMILIES)) removeStoredFamily(family)
})
