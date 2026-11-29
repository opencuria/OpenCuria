import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import HarnessMarkdown from './HarnessMarkdown.vue'

vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))
vi.mock('@/components/common/CopyButton.vue', () => ({
  default: {
    props: ['text', 'label', 'disabled'],
    template: '<button data-testid="code-copy" :disabled="disabled">{{ text }}</button>',
  },
}))

function mountMarkdown(text: string, streaming = false) {
  return mount(HarnessMarkdown, { props: { text, streaming } })
}

describe('HarnessMarkdown code block copying', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('adds a copy action with exact decoded source text and keeps prose boundaries', () => {
    const wrapper = mountMarkdown('Before\n\n```ts\nconst value = "&"\n  next()\n```\n\nAfter')
    const block = wrapper.get('[data-testid="harness-code-block"]')
    const exactCode = block.get('code').element.textContent
    expect(exactCode).toBe('const value = "&"\n  next()\n')
    expect(block.get('[data-testid="code-copy"]').element.textContent).toBe(exactCode)
    expect(wrapper.find('p').text()).toBe('Before')
    const paragraphs = wrapper.findAll('p')
    expect(paragraphs[paragraphs.length - 1]?.text()).toBe('After')
    expect(wrapper.find('p code').exists()).toBe(false)
  })

  it('hides/disables assistant code copying during streaming but permits user markdown defaults', () => {
    const streaming = mountMarkdown('```js\nrun()\n```', true)
    expect(streaming.get('[data-testid="code-copy"]').attributes('disabled')).toBeDefined()

    const regular = mountMarkdown('```js\nrun()\n```')
    expect(regular.get('[data-testid="code-copy"]').attributes('disabled')).toBeUndefined()
  })

  it('sanitizes raw HTML in fenced code and copies only text without language/fences', () => {
    const wrapper = mountMarkdown('```html\n<img src=x onerror=alert(1)>\n```')
    const code = wrapper.get('code')
    const exactCode = code.element.textContent
    expect(exactCode).toBe('<img src=x onerror=alert(1)>\n')
    expect(code.find('img').exists()).toBe(false)
    expect(wrapper.get('[data-testid="code-copy"]').element.textContent).toBe(exactCode)
    expect(wrapper.get('code').classes()).toContain('language-html')
  })
})
