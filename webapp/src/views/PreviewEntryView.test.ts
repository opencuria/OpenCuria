import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import PreviewEntryView from './PreviewEntryView.vue'
import { previewEntry } from '@/services/previews.api'
import { signInRouter } from './viewRouter.fixtures'

vi.mock('@/services/previews.api', () => ({ previewEntry: vi.fn() }))

const replace = vi.fn()

afterEach(() => {
  vi.unstubAllGlobals()
  replace.mockReset()
})

async function mountEntry(path: string) {
  vi.stubGlobal('location', { replace })
  const router = await signInRouter(path)
  const wrapper = mount(PreviewEntryView, {
    global: { plugins: [router], stubs: { LoadingSpinner: true } },
  })
  await flushPromises()
  return wrapper
}

describe('PreviewEntryView', () => {
  it('goes back to the preview with the entry URL the server issued', async () => {
    vi.mocked(previewEntry).mockResolvedValue({
      url: 'https://k3x7.preview.test/__opencuria/auth?ticket=t&path=%2Ftodos',
      expires_in: 60,
    })
    await mountEntry('/preview/k3x7?path=%2Ftodos')
    expect(previewEntry).toHaveBeenCalledWith('k3x7', '/todos')
    expect(replace).toHaveBeenCalledWith(
      'https://k3x7.preview.test/__opencuria/auth?ticket=t&path=%2Ftodos',
    )
  })

  it('says why a preview cannot open', async () => {
    vi.mocked(previewEntry).mockRejectedValue(new Error('Preview not found'))
    const wrapper = await mountEntry('/preview/gone')
    expect(previewEntry).toHaveBeenCalledWith('gone', '/')
    expect(wrapper.get('[data-testid="preview-entry-error"]').text()).toBe('Preview not found')
    expect(replace).not.toHaveBeenCalled()
  })
})
