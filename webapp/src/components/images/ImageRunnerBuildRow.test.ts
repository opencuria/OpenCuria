import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { RunnerImageBuild } from '@opencuria/client/types/images'
import {
  buildImageInstance,
  buildListedRunnerBuild,
  buildRunnerBuild,
} from '@opencuria/client/types/images.fixtures'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'

import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import ImageRunnerBuildRow from './ImageRunnerBuildRow.vue'
import ImageStatusBadge from './ImageStatusBadge.vue'
import ImageVersionList from './ImageVersionList.vue'

const stubs = {
  ...dropdownMenuStubs,
  DropdownMenuItem: {
    inheritAttrs: false,
    emits: ['select'],
    template: '<button type="button" v-bind="$attrs" @click="$emit(\'select\')"><slot /></button>',
  },
}

interface RowProps {
  build?: RunnerImageBuild | null
  canManage?: boolean
  locked?: boolean
  busy?: boolean
  online?: boolean
}

function mountRow({ online = true, ...props }: RowProps = {}) {
  return mount(ImageRunnerBuildRow, {
    props: {
      runner: buildRunner({
        id: 'runner-abcdef123',
        name: '',
        status: online ? 'online' : 'offline',
      }),
      build: buildListedRunnerBuild(),
      canManage: true,
      locked: false,
      busy: false,
      ...props,
    },
    global: { stubs },
  })
}

function actionIds(wrapper: ReturnType<typeof mountRow>): (string | undefined)[] {
  return wrapper
    .findAll('[data-testid^="image-runner-"]')
    .map((element) => element.attributes('data-testid'))
    .filter((id) => !['image-runner-row', 'image-runner-menu'].includes(id ?? ''))
}

describe('ImageRunnerBuildRow', () => {
  it('names the runner and offers the next step first', async () => {
    const wrapper = mountRow()
    expect(wrapper.text()).toContain('runner-a')
    expect(wrapper.getComponent(ImageStatusBadge).props('status').label).toBe('Ready')
    expect(actionIds(wrapper)).toEqual([
      'image-runner-rebuild',
      'image-runner-deactivate',
      'image-runner-remove',
    ])
    await wrapper.get('[data-testid="image-runner-rebuild"]').trigger('click')
    await wrapper.get('[data-testid="image-runner-remove"]').trigger('click')
    const emitted = wrapper.emitted<[{ id: string }]>('action') ?? []
    expect(emitted.map(([action]) => action.id)).toEqual(['rebuild', 'remove'])
  })

  it('lets members only read the build log', () => {
    const failed = mountRow({
      build: buildListedRunnerBuild({ status: 'failed' }),
      canManage: false,
    })
    expect(actionIds(failed)).toEqual(['image-runner-view_log'])
    expect(mountRow({ canManage: false }).find('[data-testid="image-runner-menu"]').exists()).toBe(
      false,
    )
  })

  it('builds on a runner without a build and waits while busy, offline or locked', () => {
    const fresh = mountRow({ build: null, online: false })
    expect(fresh.text()).toContain('Offline')
    expect(actionIds(fresh)).toEqual(['image-runner-build'])
    const busy = mountRow({ busy: true })
    expect(busy.get('[data-testid="image-runner-rebuild"]').attributes('disabled')).toBeDefined()
    expect(busy.get('[data-testid="image-runner-menu"]').attributes('disabled')).toBeDefined()
    expect(actionIds(mountRow({ locked: true }))).toEqual([])
  })

  it('shows listed versions on demand and passes deletions up', async () => {
    const old = buildImageInstance({ id: 'v1', version: 1 })
    const build = buildListedRunnerBuild({
      versions: [buildImageInstance({ id: 'v2', version: 2, is_latest: true }), old],
    })
    const wrapper = mountRow({ build })
    const toggle = wrapper.get('[data-testid="image-runner-versions-toggle"]')
    expect(toggle.text()).toBe('2 versions')
    expect(wrapper.findComponent(ImageVersionList).exists()).toBe(false)
    await toggle.trigger('click')
    const list = wrapper.getComponent(ImageVersionList)
    expect(list.props('canDelete')).toBe(true)
    list.vm.$emit('delete', old)
    expect(wrapper.emitted('deleteVersion')).toEqual([[old]])
    expect(
      mountRow({ build: buildRunnerBuild() })
        .find('[data-testid="image-runner-versions-toggle"]')
        .exists(),
    ).toBe(false)
  })
})
