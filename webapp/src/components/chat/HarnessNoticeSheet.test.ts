import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

import type { NoticeSheetState } from '@opencuria/chat-core/composerSheets'
import HarnessNoticeSheet from './HarnessNoticeSheet.vue'

const RETRY = '[data-testid="composer-notice-retry"]'

describe('HarnessNoticeSheet', () => {
  it('renders an error notice and emits dismiss', async () => {
    const wrapper = mount(HarnessNoticeSheet, {
      props: {
        notice: { messageId: 'msg-2', text: 'provider exploded', tone: 'error' },
      },
    })

    expect(wrapper.get('[data-testid="composer-notice-text"]').text()).toBe('provider exploded')
    await wrapper.get('[data-testid="composer-notice-dismiss"]').trigger('click')
    expect(wrapper.emitted('dismiss')).toEqual([['msg-2']])
  })

  describe('of a reached limit', () => {
    const usage = 'https://chatgpt.com/settings/usage'
    const limit: NoticeSheetState = {
      messageId: 'msg-2',
      text: `Limit reached. Usage: ${usage}`,
      tone: 'error',
    }

    beforeEach(() => {
      vi.useFakeTimers({ now: new Date(2026, 10, 18, 14, 0) })
    })
    afterEach(() => {
      vi.useRealTimers()
    })

    it.each([
      ['today', new Date(2026, 10, 18, 18, 40), /: Today, 0?(18|6):40/],
      ['tomorrow', new Date(2026, 10, 19, 1, 40), /: Tomorrow, 0?1:40/],
    ])('says that it resets %s', (_day, retryAt, expected) => {
      const wrapper = mount(HarnessNoticeSheet, {
        props: { notice: { ...limit, retryAt: retryAt.toISOString() } },
      })
      expect(wrapper.get(RETRY).text()).toMatch(expected)
    })

    it('notices when the limit has reset while it stays open', async () => {
      const wrapper = mount(HarnessNoticeSheet, {
        props: { notice: { ...limit, retryAt: new Date(2026, 10, 18, 14, 1).toISOString() } },
      })
      await vi.advanceTimersByTimeAsync(60_000)
      expect(wrapper.get(RETRY).text()).toBe('Available again')
    })

    it('links the usage page and names no time when none is known', () => {
      const wrapper = mount(HarnessNoticeSheet, { props: { notice: limit } })
      expect(wrapper.get('[data-testid="composer-notice-text"]').text()).toBe(limit.text)
      expect(wrapper.get('a').attributes()).toMatchObject({
        href: usage,
        target: '_blank',
        rel: 'noopener noreferrer',
      })
      expect(wrapper.find(RETRY).exists()).toBe(false)
    })
  })
})
