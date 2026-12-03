/** Vitest setup: every test starts with empty browser storage. */
import { beforeEach } from 'vitest'
import { STORED, STORED_FAMILIES, removeStored, removeStoredFamily } from '@/lib/browserStorage'

// jsdom does no layout and has no Element.scrollIntoView, which every browser offers.
if (typeof Element !== 'undefined' && !('scrollIntoView' in Element.prototype)) {
  Object.defineProperty(Element.prototype, 'scrollIntoView', {
    configurable: true,
    value: () => undefined,
  })
}

beforeEach(() => {
  // Tests in the node environment have no browser storage.
  if (typeof window === 'undefined') return
  for (const stored of Object.values(STORED)) removeStored(stored)
  for (const family of Object.values(STORED_FAMILIES)) removeStoredFamily(family)
})
