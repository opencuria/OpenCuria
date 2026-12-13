import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { ImageStatus } from '@opencuria/chat-core/imageDefinitionLifecycle'

import ImageStatusBadge from './ImageStatusBadge.vue'

function badge(status: ImageStatus) {
  return mount(ImageStatusBadge, { props: { status } }).get('[data-testid="image-status"]')
}

describe('ImageStatusBadge', () => {
  it('names the status in its tone', () => {
    const ready = badge({ label: 'Ready', tone: 'success' })
    expect(ready.text()).toBe('Ready')
    expect(ready.attributes('data-tone')).toBe('success')
    expect(ready.classes()).toContain('text-success')
    expect(ready.find('.animate-spin').exists()).toBe(false)
    expect(badge({ label: 'Failed', tone: 'danger' }).classes()).toContain('text-destructive')
    expect(badge({ label: 'Disabled', tone: 'muted' }).classes()).toContain('bg-muted')
  })

  it('spins while the state changes', () => {
    const building = badge({ label: 'Building', tone: 'progress' })
    expect(building.classes()).toContain('text-primary')
    expect(building.find('.animate-spin').exists()).toBe(true)
  })
})
