import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { ImageInstance } from '@opencuria/client/types/images'
import { buildImageInstance } from '@opencuria/client/types/images.fixtures'

import ImageVersionList from './ImageVersionList.vue'

function version(overrides: Partial<ImageInstance>): ImageInstance {
  return buildImageInstance({ created_at: '2026-09-06T07:07:00Z', ...overrides })
}

function mountList(versions: ImageInstance[], canDelete = true) {
  return mount(ImageVersionList, { props: { versions, canDelete } })
}

function rows(wrapper: ReturnType<typeof mountList>) {
  return wrapper.findAll('[data-testid="image-version-row"]')
}

describe('ImageVersionList', () => {
  it('lists version, retention, message and the known facts', () => {
    const wrapper = mountList([
      version({
        id: 'v3',
        version: 3,
        retention: 'latest',
        is_latest: true,
        message: 'Installed Playwright',
        size_bytes: 2 * 1024 ** 3,
        workspace_count: 2,
      }),
      version({ id: 'v2', version: 2, retention: 'kept', workspace_count: 1 }),
      version({ id: 'v1', version: null, retention: 'expires_when_unused' }),
    ])
    const [latest, kept, old] = rows(wrapper)
    expect(latest?.text()).toContain('v3')
    expect(latest?.text()).toContain('Latest')
    expect(latest?.text()).toContain('Installed Playwright')
    expect(latest?.text()).toContain('2.0 GiB · Used by 2 workspaces')
    expect(kept?.get('p.text-muted-foreground').text()).toMatch(/· Used by 1 workspace$/)
    expect(old?.text()).toContain('Removed when unused')
    expect(old?.text()).not.toContain('Used by')
  })

  it('shows capture and build progress and failures', () => {
    const wrapper = mountList([
      version({ id: 'a', status: 'capturing' }),
      version({ id: 'b', status: 'building' }),
      version({ id: 'c', status: 'failed', retention: 'kept' }),
    ])
    const [capturing, building, failed] = rows(wrapper)
    expect(capturing?.text()).toContain('Capturing…')
    expect(building?.text()).toContain('Building…')
    expect(failed?.text()).toContain('Failed')
  })

  it('deletes only older, settled versions when allowed', async () => {
    const versions = [
      version({ id: 'latest', version: 3, is_latest: true }),
      version({ id: 'old', version: 2 }),
      version({ id: 'busy', version: 1, status: 'deleting' }),
      version({ id: 'unnumbered' }),
    ]
    const wrapper = mountList(versions)
    const buttons = wrapper.findAll('[data-testid="image-version-delete"]')
    expect(buttons.map((button) => button.attributes('aria-label'))).toEqual([
      'Delete v2',
      'Delete version',
    ])
    await buttons[0]?.trigger('click')
    expect(wrapper.emitted('delete')).toEqual([[versions[1]]])
    expect(mountList(versions, false).find('[data-testid="image-version-delete"]').exists()).toBe(
      false,
    )
  })
})
