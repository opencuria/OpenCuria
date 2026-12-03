import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import CapturedImagesPanel from './CapturedImagesPanel.vue'
import type { CapturedImage, ImageInstance } from '@opencuria/client/types/images'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import { buildCapturedImage, buildImageInstance } from '@opencuria/client/types/images.fixtures'
import { nth, present } from '@/components/queries.fixtures'

const { requestDeletion } = vi.hoisted(() => ({
  requestDeletion: vi.fn(() =>
    Promise.resolve({
      id: 'request',
      phase: 'waiting_dependency',
      diagnostic: 'Pinned workspace',
      can_cancel: true,
    }),
  ),
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ isAdmin: false }) }))
vi.mock('@/services/runnerStorage.api', () => ({
  listDeletions: vi.fn(() => Promise.resolve([])),
  requestDeletion,
  cancelDeletion: vi.fn(),
  previewDeletion: vi.fn(),
}))

const fetchCapturedImages = vi.fn(() => Promise.resolve(undefined))
const renameCapturedImage = vi.fn(() => Promise.resolve(true))

function version(patch: Partial<ImageInstance>): ImageInstance {
  return buildImageInstance({
    id: 'v',
    name: 'Before refactor',
    status: 'ready',
    size_bytes: 1024,
    created_at: '2026-01-01T00:00:00.000Z',
    runner_ref: 'art',
    created_by_id: 1,
    source_workspace_id: 'ws-12345678',
    captured_image_id: 'line-1',
    ...patch,
  })
}

const image: CapturedImage = buildCapturedImage({
  id: 'line-1',
  name: 'Before refactor',
  runner_id: 'r',
  created_by_id: 1,
  created_at: '2026-01-01T00:00:00.000Z',
  latest_id: 'v2',
  latest_version: 2,
  total_size_bytes: 2048,
  workspace_count: 1,
  versions: [
    version({ id: 'v2', version: 2, is_latest: true, retention: 'latest', message: 'Node 22' }),
    version({
      id: 'v1',
      version: 1,
      retention: 'kept',
      message: 'Initial',
      workspace_count: 1,
    }),
  ],
})

const imageStore = {
  capturedImages: [image],
  loading: false,
  capturedImagesLoaded: true,
  error: null,
  fetchCapturedImages,
  renameCapturedImage,
}

vi.mock('@/stores/images', () => ({
  useImageStore: () => imageStore,
}))

vi.mock('@/composables/usePolling', () => ({
  usePolling: () => ({ start: vi.fn() }),
}))

function mountPanel() {
  return mount(CapturedImagesPanel, {
    attachTo: document.body,
    global: {
      stubs: {
        CreateImageInstanceDialog: { template: '<div />' },
        CreateWorkspaceFromImageInstanceDialog: {
          props: ['capturedImageId'],
          template: '<div data-testid="new-workspace" :data-image="capturedImageId"><slot /></div>',
        },
        ...dialogStubs,
        Collapsible: { template: '<div><slot /></div>' },
        CollapsibleTrigger: { template: '<button><slot /></button>' },
        CollapsibleContent: { template: '<div><slot /></div>' },
      },
    },
  })
}

describe('CapturedImagesPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    imageStore.capturedImages = [image]
    imageStore.loading = false
    imageStore.capturedImagesLoaded = true
  })

  it('shows a capture in progress without offering a workspace before a ready version exists', () => {
    imageStore.capturedImages = [
      {
        ...image,
        latest_id: null,
        latest_version: null,
        versions: [version({ status: 'capturing' })],
      },
    ]
    const wrapper = mountPanel()
    try {
      expect(wrapper.text()).toContain('Capturing…')
      expect(wrapper.text()).toContain('No ready version')
      expect(wrapper.find('[data-testid="new-workspace"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('shows one row per image with its versions, usage and latest version', async () => {
    const wrapper = mountPanel()
    await flushPromises()
    try {
      expect(wrapper.findAll('[data-testid="captured-image-row"]')).toHaveLength(1)
      expect(wrapper.text()).toContain('2 versions')
      expect(wrapper.text()).toContain('used by 1 workspace')
      const rows = wrapper.findAll('[data-testid="image-version-row"]')
      expect(nth(rows, 0).text()).toContain('v2')
      expect(nth(rows, 0).text()).toContain('Latest')
      expect(nth(rows, 1).text()).toContain('Kept')
      // Usage is a count; which workspaces use a version stays private.
      expect(nth(rows, 1).text()).toContain('Used by 1 workspace')
      expect(nth(rows, 0).text()).not.toContain('Used by')
      expect(wrapper.get('[data-testid="new-workspace"]').attributes('data-image')).toBe('line-1')
    } finally {
      wrapper.unmount()
    }
  })

  it('only offers deleting non-latest versions individually', async () => {
    const wrapper = mountPanel()
    await flushPromises()
    try {
      const deletes = wrapper.findAll('[data-testid="image-version-delete"]')
      expect(deletes).toHaveLength(1)
      await nth(deletes, 0).trigger('click')
      await flushPromises()
      await present(wrapper.findAll('button').find((b) => b.text() === 'Delete')).trigger('click')
      await flushPromises()
      expect(requestDeletion).toHaveBeenCalledWith(
        { target_type: 'image', target_id: 'v1' },
        'deferred',
        '',
      )
    } finally {
      wrapper.unmount()
    }
  })

  it('deletes the whole image through a confirmation dialog instead of window.confirm', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm')
    const wrapper = mountPanel()
    await flushPromises()

    try {
      await wrapper.get('button[title="Delete image"]').trigger('click')
      await flushPromises()
      expect(confirmSpy).not.toHaveBeenCalled()
      expect(wrapper.text()).toContain('All versions are deleted once no workspace uses them.')

      const deleteBtn = wrapper.findAll('button').find((b) => b.text() === 'Delete')
      expect(deleteBtn).toBeTruthy()
      await present(deleteBtn).trigger('click')
      await flushPromises()

      expect(requestDeletion).toHaveBeenCalledWith(
        { target_type: 'captured_image', target_id: 'line-1' },
        'deferred',
        '',
      )
      expect(wrapper.text()).toContain('Waiting until unused')
      expect(wrapper.text()).toContain('Pinned workspace')
    } finally {
      wrapper.unmount()
      confirmSpy.mockRestore()
    }
  })
})
