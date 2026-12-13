import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useSidePanelStore } from './sidePanel'
import { MIN_PANEL_WIDTH } from '@/lib/sidePanel'
import { readStored, STORED, writeStored } from '@/lib/browserStorage'
import { present } from '@/components/queries.fixtures'

describe('sidePanel store', () => {
  beforeEach(() => {
    Object.defineProperty(window, 'innerWidth', { value: 1280, configurable: true })
    setActivePinia(createPinia())
  })

  it('restores the persisted open state and tab', () => {
    writeStored(STORED.sidePanelState, JSON.stringify({ isOpen: true, activeTab: 'files' }))
    const store = useSidePanelStore()
    expect(store.isOpen).toBe(true)
    expect(store.activeTab).toBe('files')
    expect(store.hasOpened).toBe(true)
  })

  it('toggles visibility and persists it', () => {
    const store = useSidePanelStore()
    store.toggle()
    expect(store.isOpen).toBe(true)
    expect(store.hasOpened).toBe(true)
    expect(JSON.parse(present(readStored(STORED.sidePanelState)))).toMatchObject({
      isOpen: true,
    })
    store.toggle()
    expect(store.isOpen).toBe(false)
    expect(JSON.parse(present(readStored(STORED.sidePanelState)))).toMatchObject({
      isOpen: false,
    })
  })

  it('clamps and persists the panel width', () => {
    const store = useSidePanelStore()
    store.setWidth(100)
    expect(store.width).toBe(MIN_PANEL_WIDTH)
    store.setWidth(440)
    store.persistWidth()
    expect(readStored(STORED.sidePanelWidth)).toBe('440')
  })
})
