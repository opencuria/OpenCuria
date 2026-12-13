import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { RunnerStorageGeneration } from '@opencuria/client/types/runners'
import {
  buildStorageGeneration,
  buildStorageWorkspace,
} from '@opencuria/client/types/runners.fixtures'

import RunnerImageRow from './RunnerImageRow.vue'

function mountRow(overrides: Partial<RunnerStorageGeneration>, pressed = false) {
  return mount(RunnerImageRow, {
    props: { image: buildStorageGeneration({ name: 'node-dev', ...overrides }), pressed },
  })
}

describe('RunnerImageRow', () => {
  it('names a built image by its definition with size, dependents and state', async () => {
    const wrapper = mountRow({
      line_name: 'Node',
      generation: 3,
      definition_name: 'Node recipe',
      size_bytes: 2 * 1024 ** 3,
      dependencies: [buildStorageWorkspace({ id: 'a' }), buildStorageWorkspace({ id: 'b' })],
      is_latest: true,
      status: 'delete_failed',
      message: 'Rebuilt nightly',
    })
    const button = wrapper.get('button')
    expect(button.attributes('aria-label')).toBe('Inspect image node-dev')
    expect(button.attributes('aria-pressed')).toBe('false')
    expect(wrapper.text()).toContain('Node · v3')
    expect(wrapper.text()).toContain('Node recipe')
    expect(wrapper.text()).toContain('Rebuilt nightly')
    expect(wrapper.text()).toContain('2.0 GiB')
    expect(wrapper.text()).toContain('2 dependents')
    expect(wrapper.text()).toContain('Latest')
    expect(wrapper.text()).toContain('delete failed')
    await button.trigger('click')
    expect(wrapper.emitted('select')).toEqual([[wrapper.props('image')]])
  })

  it('names a capture by its owner and falls back without a source', () => {
    const source = (overrides: Partial<RunnerStorageGeneration>) =>
      mountRow(overrides).get('span.mt-1').text()
    expect(source({ origin_type: 'workspace_capture', owner_label: 'Ada' })).toBe('Ada')
    expect(source({ origin_type: 'workspace_capture' })).toBe('Capture')
    expect(source({})).toBe('Unknown definition')
    expect(mountRow({}, true).get('button').attributes('aria-pressed')).toBe('true')
  })
})
