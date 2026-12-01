import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick, ref } from 'vue'

import HarnessMarkdown from './HarnessMarkdown.vue'
import HarnessMentionImages, { type MentionFileToken } from './HarnessMentionImages.vue'
import ImageLightbox from './ImageLightbox.vue'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { resetWorkspaceFiles, workspaceFiles } from '@/services/workspaceFiles.fixtures'

vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

const files = workspaceFiles()

function fileToken(path: string, overrides: Partial<MentionFileToken> = {}): MentionFileToken {
  const raw = `@file:${path}`
  return {
    kind: 'file',
    path,
    raw,
    name: path.split('/').pop() ?? path,
    start: 0,
    end: raw.length,
    ...overrides,
  }
}

function mountMarkdown(
  text: string,
  workspaceId = 'ws-mentions',
  extra: { compact?: boolean; onPrimary?: boolean; mentions?: boolean } = {},
) {
  return mount(HarnessMarkdown, {
    props: { text, ...extra },
    attachTo: document.body,
    global: {
      provide: {
        [harnessWorkspaceIdKey as symbol]: ref(workspaceId),
      },
      stubs: { teleport: true },
    },
  })
}

async function flushBadges(): Promise<void> {
  await nextTick()
  await nextTick()
  await new Promise((resolve) => setTimeout(resolve, 60))
}

describe('HarnessMarkdown mentions', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    resetWorkspaceFiles()
    class ResizeObserverStub {
      observe(): void {}
      disconnect(): void {}
      unobserve(): void {}
    }
    vi.stubGlobal('ResizeObserver', ResizeObserverStub)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('renders file and agent tokens as inline colored badges in user history', async () => {
    const wrapper = mountMarkdown(
      'Fix @file:/workspace/src/a.ts with @agent:plan now',
      'ws-mentions',
      { onPrimary: true, mentions: true },
    )
    await flushBadges()

    const files = wrapper.findAll('[data-testid="mention-badge-file"]')
    expect(files).toHaveLength(1)
    // Badge shows filename only; full path stays in the title tooltip.
    expect(files[0]!.text()).toBe('a.ts')
    expect(files[0]!.text()).not.toContain('src/a.ts')
    expect(files[0]!.attributes('data-path')).toBe('/workspace/src/a.ts')
    expect(files[0]!.attributes('title')).toBe('/workspace/src/a.ts')
    expect(files[0]!.classes().join(' ')).toContain('bg-primary-foreground/15')
    expect(files[0]!.find('[data-testid="mention-badge-icon"]').exists()).toBe(true)

    const agents = wrapper.findAll('[data-testid="mention-badge-agent"]')
    expect(agents).toHaveLength(1)
    expect(agents[0]!.text()).toBe('@agent:plan')
    expect(agents[0]!.attributes('data-agent')).toBe('plan')
    expect(agents[0]!.classes().join(' ')).toContain('text-primary-foreground')

    // The raw `@file:` text is replaced by the badge; the agent badge keeps
    // its `@agent:name` label (query by data-testid, not raw text).
    expect(wrapper.text()).not.toContain('@file:/workspace/src/a.ts')
    expect(wrapper.find('[data-testid="mention-badge-agent"]').text()).toBe('@agent:plan')
    expect(wrapper.text()).toContain('now')
  })

  it('ignores sandbox escapes and malformed tokens', async () => {
    const wrapper = mountMarkdown(
      'Bad @file:/workspace/../etc/passwd and @file: plus @agent: plus @file:not-a-path stuck@email.com',
      'ws-mentions',
      { mentions: true },
    )
    await flushBadges()

    expect(wrapper.findAll('[data-testid="mention-badge-file"]')).toHaveLength(0)
    expect(wrapper.findAll('[data-testid="mention-badge-agent"]')).toHaveLength(0)
    expect(wrapper.find('[data-testid="mention-images"]').exists()).toBe(false)
    expect(wrapper.emitted('mention-images')?.slice(-1)[0]?.[0]).toEqual([])
    expect(wrapper.text()).toContain('stuck@email.com')
    expect(files.link).not.toHaveBeenCalled()
  })

  it('leaves code blocks and assistant responses unchanged', async () => {
    const code = mountMarkdown('`@file:/workspace/a.ts` and `@agent:plan`', 'ws-mentions', {
      mentions: true,
    })
    await flushBadges()
    expect(code.findAll('[data-testid="mention-badge-file"]')).toHaveLength(0)
    expect(code.findAll('[data-testid="mention-badge-agent"]')).toHaveLength(0)
    expect(code.find('code').text()).toContain('@file:/workspace/a.ts')
    expect(code.find('[data-testid="mention-images"]').exists()).toBe(false)
    const imageCode = mountMarkdown('`@file:/workspace/secret.png`', 'ws-mentions', {
      mentions: true,
    })
    await flushBadges()
    expect(imageCode.find('[data-testid="mention-images"]').exists()).toBe(false)
    expect(imageCode.emitted('mention-images')?.slice(-1)[0]?.[0]).toEqual([])
    expect(files.link).not.toHaveBeenCalled()

    const assistant = mountMarkdown('Fix @file:/workspace/a.ts with @agent:plan', 'ws-mentions')
    await flushBadges()
    expect(assistant.findAll('[data-testid="mention-badge-file"]')).toHaveLength(0)
    expect(assistant.findAll('[data-testid="mention-badge-agent"]')).toHaveLength(0)
    expect(assistant.text()).toContain('@file:/workspace/a.ts')
    expect(assistant.find('[data-testid="mention-images"]').exists()).toBe(false)
  })
})

describe('HarnessMentionImages', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    resetWorkspaceFiles()
    class ResizeObserverStub {
      observe(): void {}
      disconnect(): void {}
      unobserve(): void {}
    }
    vi.stubGlobal('ResizeObserver', ResizeObserverStub)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  function mountStrip(
    tokens: MentionFileToken[],
    workspaceId = 'ws-strip',
    extra: { removable?: boolean; onPrimary?: boolean } = {},
  ) {
    return mount(HarnessMentionImages, {
      props: { tokens, workspaceId, ...extra },
      attachTo: document.body,
      global: {
        provide: {
          [harnessWorkspaceIdKey as symbol]: ref(workspaceId),
        },
        stubs: { teleport: true },
      },
    })
  }

  it('bounds wide and tall previews and opens the full image in the lightbox', async () => {
    const wrapper = mountStrip([
      fileToken('/workspace/wide.png'),
      fileToken('/workspace/tall.png', { start: 40 }),
    ])
    await flushPromises()
    const tiles = wrapper.findAll('.relative.w-20')
    expect(tiles).toHaveLength(2)
    const buttons = wrapper.findAll('[data-testid="workspace-media-button"]')
    expect(buttons[0]!.classes()).toContain('h-14')
    expect(buttons[0]!.classes()).toContain('w-full')
    expect(wrapper.findAll('[data-testid="workspace-media-image"]')[0]!.classes()).toContain(
      'object-contain',
    )
    await buttons[0]!.trigger('click')
    expect(wrapper.findComponent(ImageLightbox).props('src')).toBe(
      'https://files.test/content/workspace/wide.png',
    )
  })

  it('ignores non-image and escaping tokens without fetching', () => {
    const wrapper = mountStrip(
      [
        fileToken('/workspace/a.ts'),
        fileToken('/workspace/../etc/passwd'),
        { kind: 'file', path: '/etc/passwd', start: 0, end: 5 },
      ],
      'ws-strip-absent',
    )

    expect(wrapper.html()).not.toContain('mention-images')
    expect(files.link).not.toHaveBeenCalled()
  })
})
