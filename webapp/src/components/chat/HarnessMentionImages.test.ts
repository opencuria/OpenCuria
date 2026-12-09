import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { ref } from 'vue'

import HarnessMentionImages from './HarnessMentionImages.vue'
import ImageLightbox from './ImageLightbox.vue'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { resetWorkspaceFiles, workspaceFiles } from '@/services/workspaceFiles.fixtures'
import { FakeResizeObserver } from '@/components/observers.fixtures'
import { nth } from '@/components/queries.fixtures'

/** A token the strip shows, as its props declare it. */
type MentionFileToken = InstanceType<typeof HarnessMentionImages>['$props']['tokens'][number]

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

describe('HarnessMentionImages', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    resetWorkspaceFiles()
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)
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
    expect(nth(buttons, 0).classes()).toContain('h-14')
    expect(nth(buttons, 0).classes()).toContain('w-full')
    expect(nth(wrapper.findAll('[data-testid="workspace-media-image"]'), 0).classes()).toContain(
      'object-contain',
    )
    await nth(buttons, 0).trigger('click')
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

  it('shows named fallback tiles without a workspace and removes tokens by offset', async () => {
    const wrapper = mountStrip(
      [
        fileToken('/workspace/src/shot.png', { start: 3, end: 30 }),
        fileToken('/workspace/out/chart.png', { start: 40, end: 66, label: 'Chart' }),
      ],
      '',
      { removable: true, onPrimary: true },
    )
    await flushPromises()
    expect(files.link).not.toHaveBeenCalled()
    const fallbacks = wrapper.findAll('[data-testid="mention-image-fallback"]')
    expect(fallbacks.map((tile) => tile.text())).toEqual(['src/shot.png', 'Chart'])
    expect(nth(fallbacks, 0).classes()).toContain('text-primary-foreground')
    await nth(wrapper.findAll('[data-testid="mention-image-remove"]'), 1).trigger('click')
    expect(wrapper.emitted('remove')).toEqual([[40, 66]])
  })

  it('offers no remove button in history', async () => {
    const wrapper = mountStrip([fileToken('/workspace/a.png')], '')
    await flushPromises()
    expect(wrapper.find('[data-testid="mention-image-remove"]').exists()).toBe(false)
    expect(nth(wrapper.findAll('[data-testid="mention-image-fallback"]'), 0).classes()).toContain(
      'text-muted-foreground',
    )
  })
})
