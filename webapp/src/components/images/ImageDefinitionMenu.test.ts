import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { ImageDefinition } from '@opencuria/client/types/images'
import { buildImageDefinition } from '@opencuria/client/types/images.fixtures'

import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import ImageDefinitionMenu from './ImageDefinitionMenu.vue'

const stubs = {
  ...dropdownMenuStubs,
  DropdownMenuItem: {
    inheritAttrs: false,
    emits: ['select'],
    template: '<button type="button" v-bind="$attrs" @click="$emit(\'select\')"><slot /></button>',
  },
}

function mountMenu(overrides: Partial<ImageDefinition> = {}, busy = false) {
  return mount(ImageDefinitionMenu, {
    props: { definition: buildImageDefinition({ name: 'Node', ...overrides }), busy },
    global: { stubs },
  })
}

function items(wrapper: ReturnType<typeof mountMenu>): string[] {
  return wrapper
    .findAll('[data-testid^="image-definition-"]:not([data-testid="image-definition-menu"])')
    .map((item) => item.text())
}

describe('ImageDefinitionMenu', () => {
  it('offers edit, duplicate and delete for an own recipe', async () => {
    const wrapper = mountMenu()
    expect(items(wrapper)).toEqual(['Edit', 'Duplicate', 'Delete'])
    for (const id of ['edit', 'duplicate', 'delete']) {
      await wrapper.get(`[data-testid="image-definition-${id}"]`).trigger('click')
    }
    expect(Object.keys(wrapper.emitted())).toEqual(
      expect.arrayContaining(['edit', 'duplicate', 'delete']),
    )
    expect(wrapper.get('[data-testid="image-definition-menu"]').attributes('aria-label')).toBe(
      'More actions for Node',
    )
  })

  it('only duplicates a standard recipe and enables a disabled one', async () => {
    expect(items(mountMenu({ is_standard: true }))).toEqual(['Duplicate'])
    const disabled = mountMenu({ status: 'deactivated' })
    expect(items(disabled)).toEqual(['Edit', 'Duplicate', 'Enable', 'Delete'])
    await disabled.get('[data-testid="image-definition-enable"]').trigger('click')
    expect(disabled.emitted('activate')).toHaveLength(1)
  })

  it('restores or retries a failed deletion and locks while busy', async () => {
    const failed = mountMenu({ status: 'delete_failed' })
    expect(items(failed)).toEqual(['Restore', 'Retry delete'])
    await failed.get('[data-testid="image-definition-restore"]').trigger('click')
    expect(failed.emitted('activate')).toHaveLength(1)
    expect(
      mountMenu({}, true).get('[data-testid="image-definition-menu"]').attributes('disabled'),
    ).toBeDefined()
  })
})
