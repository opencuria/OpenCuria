import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { CapturedImage } from '@opencuria/client/types/images'
import { buildCapturedImage, buildImageInstance } from '@opencuria/client/types/images.fixtures'

import CapturedImageSummary from './CapturedImageSummary.vue'

function mountSummary(image: Partial<CapturedImage>, state = { capturing: false, editing: false }) {
  const wrapper = mount(CapturedImageSummary, {
    props: {
      image: buildCapturedImage({ name: 'node-dev', ...image }),
      ...state,
      draftName: 'node-dev',
      'onUpdate:draftName': (value: string) => wrapper.setProps({ draftName: value }),
    },
    global: {
      stubs: { CollapsibleTrigger: { template: '<button class="toggle"><slot /></button>' } },
    },
  })
  return wrapper
}

describe('CapturedImageSummary', () => {
  it('shows the latest version, size and usage', () => {
    const wrapper = mountSummary({
      latest_version: 3,
      versions: [buildImageInstance(), buildImageInstance({ id: 'v2' })],
      total_size_bytes: 2 * 1024 ** 3,
      workspace_count: 1,
    })
    expect(wrapper.text()).toContain('v3')
    expect(wrapper.get('.toggle').text()).toMatch(
      /2\s+versions · 2.0 GiB\s+· used by 1\s+workspace$/,
    )
  })

  it('flags missing versions, captures, pending deletion and an offline runner', () => {
    const text = mountSummary(
      {
        latest_version: null,
        status: 'pending_deletion',
        runner_online: false,
        versions: [buildImageInstance()],
      },
      { capturing: true, editing: false },
    ).text()
    expect(text).toContain('No ready version')
    expect(text).toContain('Capturing…')
    expect(text).toContain('Deleting when unused')
    expect(text).toContain('Runner offline')
    expect(text).toMatch(/1\s+version ·/)
    expect(text).not.toContain('used by')
  })

  it('renames an active image in place', async () => {
    const view = mountSummary({})
    await view.get('[title="Rename image"]').trigger('click')
    expect(view.emitted('start-rename')).toHaveLength(1)
    expect(
      mountSummary({ status: 'pending_deletion' }).find('[title="Rename image"]').exists(),
    ).toBe(false)

    const editing = mountSummary({}, { capturing: false, editing: true })
    const input = editing.get('input')
    await input.setValue('py-dev')
    expect(editing.props('draftName')).toBe('py-dev')
    await input.trigger('keydown', { key: 'Enter' })
    await input.trigger('keydown', { key: 'Escape' })
    expect(editing.emitted('confirm-rename')).toHaveLength(1)
    expect(editing.emitted('cancel-rename')).toHaveLength(1)
  })
})
