import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import CreateImageInstanceDialog from './CreateImageInstanceDialog.vue'
import { useWorkspaceStore } from '@/stores/workspaces'
import { useRunnerStore } from '@/stores/runners'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

vi.mock('@/services/workspaces.api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/services/workspaces.api')>()),
  listCapturedImages: vi.fn(() => Promise.resolve([])),
}))

beforeEach(() => setActivePinia(createPinia()))
it.each(['running', 'stopped'] as const)(
  'captures %s without approval as a new image of the workspace',
  async (status) => {
    const workspaces = useWorkspaceStore()
    workspaces.workspaces = [
      buildWorkspace({
        id: 'w',
        name: 'Guest',
        runner_id: 'r',
        status,
        active_operation: null,
        credentials_present: false,
      }),
    ]
    const runners = useRunnerStore()
    runners.runners = [buildRunner({ id: 'r' })]
    vi.spyOn(runners, 'runnerById').mockReturnValue(buildRunner({ id: 'r' }))
    const create = vi.spyOn(workspaces, 'createImageInstance').mockResolvedValue(true)
    const wrapper = mount(CreateImageInstanceDialog, {
      global: {
        stubs: {
          ...Object.fromEntries(
            [
              'Dialog',
              'DialogContent',
              'DialogBody',
              'DialogHeader',
              'DialogTitle',
              'DialogDescription',
              'DialogFooter',
              'DialogTrigger',
              'SelectContent',
              'SelectItem',
              'SelectTrigger',
              'SelectValue',
            ].map((name) => [name, { template: '<div><slot /></div>' }]),
          ),
          Select: {
            props: ['modelValue'],
            emits: ['update:modelValue'],
            template:
              '<button data-testid="select" @click="$emit(\'update:modelValue\', \'w\')"><slot /></button>',
          },
        },
      },
    })
    expect(wrapper.text()).toContain('running processes stop')
    expect(wrapper.text()).toContain('Persistent process definitions are included')
    expect(wrapper.text()).toContain('start them manually in new workspaces')
    await wrapper.get('input').setValue('Snapshot')
    await wrapper.get('[data-testid="select"]').trigger('click')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[role="checkbox"]').exists()).toBe(false)
    expect(create).toHaveBeenCalledWith('w', { name: 'Snapshot', message: '' })
    wrapper.unmount()
  },
)
