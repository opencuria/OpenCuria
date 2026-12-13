import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { HARNESS_PAGE_SIZE } from '@opencuria/chat-core/harnessPagination'

import HarnessPageControls from './HarnessPageControls.vue'

function mountControls(page: number, totalItems: number) {
  return mount(HarnessPageControls, { props: { page, totalItems, label: 'Chat pages' } })
}

describe('HarnessPageControls', () => {
  it('stays hidden while everything fits on one page', () => {
    expect(mountControls(0, HARNESS_PAGE_SIZE).find('nav').exists()).toBe(false)
    expect(mount(HarnessPageControls, { props: { page: 0, label: 'x' } }).html()).not.toContain(
      'nav',
    )
  })

  it('names the page and the items it shows', () => {
    const total = HARNESS_PAGE_SIZE * 2 + 3
    const last = mountControls(2, total)
    expect(last.get('nav').attributes('aria-label')).toBe('Chat pages')
    expect(last.get('[data-testid="harness-page-status"]').text()).toBe(
      `Page 3 of 3 · items ${String(HARNESS_PAGE_SIZE * 2 + 1)}–${String(total)} of ${String(total)}`,
    )
    expect(mountControls(0, total).get('[data-testid="harness-page-status"]').text()).toContain(
      `items 1–${String(HARNESS_PAGE_SIZE)} of`,
    )
  })

  it('pages forward and back within bounds', async () => {
    const first = mountControls(0, HARNESS_PAGE_SIZE + 1)
    expect(first.get('[data-testid="harness-page-previous"]').attributes('disabled')).toBeDefined()
    await first.get('[data-testid="harness-page-next"]').trigger('click')
    expect(first.emitted('next')).toHaveLength(1)

    const last = mountControls(1, HARNESS_PAGE_SIZE + 1)
    expect(last.get('[data-testid="harness-page-next"]').attributes('disabled')).toBeDefined()
    await last.get('[data-testid="harness-page-previous"]').trigger('click')
    expect(last.emitted('previous')).toHaveLength(1)
  })
})
