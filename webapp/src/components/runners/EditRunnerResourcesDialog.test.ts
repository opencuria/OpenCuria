import { createPinia, setActivePinia } from 'pinia'
import { enableAutoUnmount, flushPromises, shallowMount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import EditRunnerResourcesDialog from './EditRunnerResourcesDialog.vue'
import RunnerLimitRange from './RunnerLimitRange.vue'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { present } from '@/components/queries.fixtures'
import type { Runner } from '@opencuria/client/types/runners'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'

enableAutoUnmount(afterEach)
afterEach(() => vi.useRealTimers())

const updateRunner = vi.fn()
const getRunnerMetricsLatest = vi.fn()

const runnerStore = {
  updateRunner,
}

vi.mock('@/stores/runners', () => ({
  useRunnerStore: () => runnerStore,
}))

vi.mock('@/services/runners.api', () => ({
  getRunnerMetricsLatest: (...args: unknown[]) => getRunnerMetricsLatest(...args),
}))

function makeRunner(overrides: Partial<Runner> = {}): Runner {
  return buildRunner({
    id: 'runner-1',
    name: 'Runner',
    status: 'online',
    organization_id: 'org-1',
    connected_at: null,
    disconnected_at: null,
    qemu_min_vcpus: 1,
    qemu_max_vcpus: 8,
    qemu_default_vcpus: 2,
    qemu_min_memory_mb: 1024,
    qemu_max_memory_mb: 16384,
    qemu_default_memory_mb: 4096,
    qemu_min_disk_size_gb: 20,
    qemu_max_disk_size_gb: 200,
    qemu_default_disk_size_gb: 50,
    qemu_max_active_vcpus: null,
    qemu_max_active_memory_mb: null,
    qemu_max_active_disk_size_gb: null,
    created_at: '2026-04-01T10:00:00.000Z',
    updated_at: '2026-04-01T10:00:00.000Z',
    ...overrides,
  })
}

function mountDialog(overrides: Partial<Runner> = {}): VueWrapper {
  return shallowMount(EditRunnerResourcesDialog, {
    props: { runner: makeRunner(overrides) },
    global: { renderStubDefaultSlot: true },
  })
}

function limitRange(wrapper: VueWrapper, title: string) {
  const ranges = wrapper.findAllComponents(RunnerLimitRange)
  return present(
    ranges.find((range) => range.props('title') === title),
    `${title} range`,
  )
}

/** Stubs render their attributes as strings. */
function saveEnabled(wrapper: VueWrapper): boolean {
  const buttons = wrapper.findAllComponents(Button)
  const save = present(
    buttons.find((button) => button.text() === 'Save'),
    'Save button',
  )
  return save.attributes('disabled') === 'false'
}

function dialogOpen(wrapper: VueWrapper): unknown {
  return wrapper.findComponent(Dialog).props('open')
}

async function openDialog(wrapper: VueWrapper): Promise<void> {
  wrapper.findComponent(Dialog).vm.$emit('update:open', true)
  await flushPromises()
}

async function setVcpus(wrapper: VueWrapper, bound: 'min' | 'max', value: number): Promise<void> {
  const range = limitRange(wrapper, 'vCPU')
  if (bound === 'min') range.vm.$emit('update:min', value)
  else range.vm.$emit('update:max', value)
  await flushPromises()
}

async function save(wrapper: VueWrapper): Promise<void> {
  await wrapper.get('form').trigger('submit')
  await flushPromises()
}

describe('EditRunnerResourcesDialog', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.useFakeTimers()
    updateRunner.mockReset()
    updateRunner.mockResolvedValue(true)
    getRunnerMetricsLatest.mockReset()
  })

  it('is valid with the runner defaults and submits unlimited totals as null', async () => {
    const wrapper = mountDialog()

    expect(saveEnabled(wrapper)).toBe(true)

    await openDialog(wrapper)
    await setVcpus(wrapper, 'min', 2)
    await vi.advanceTimersByTimeAsync(500)
    await flushPromises()
    expect(updateRunner).not.toHaveBeenCalled()
    await save(wrapper)

    expect(updateRunner).toHaveBeenCalledWith(
      'runner-1',
      expect.objectContaining({
        qemu_min_vcpus: 2,
        qemu_max_vcpus: 8,
        qemu_default_vcpus: 2,
        qemu_max_active_vcpus: null,
        qemu_max_active_memory_mb: null,
        qemu_max_active_disk_size_gb: null,
      }),
    )
  })

  it('is invalid when a minimum is not positive', async () => {
    const wrapper = mountDialog()

    await openDialog(wrapper)
    await setVcpus(wrapper, 'min', 0)

    expect(saveEnabled(wrapper)).toBe(false)

    await save(wrapper)
    expect(updateRunner).not.toHaveBeenCalled()
  })

  it('keeps the limits dialog open after a failed Save', async () => {
    updateRunner.mockResolvedValueOnce(false)
    const wrapper = mountDialog()
    await openDialog(wrapper)
    await setVcpus(wrapper, 'min', 3)
    await save(wrapper)
    expect(dialogOpen(wrapper)).toBe(true)
    expect(wrapper.get('[role="alert"]').text()).toContain('Failed to update')
    expect(limitRange(wrapper, 'vCPU').props('min')).toBe(3)
    await save(wrapper)
    expect(dialogOpen(wrapper)).toBe(false)
    expect(updateRunner).toHaveBeenCalledTimes(2)
  })

  it('shows and saves stored limits off the step as stored', async () => {
    const wrapper = mountDialog({
      qemu_min_memory_mb: 1000,
      qemu_default_memory_mb: 3000,
      qemu_max_memory_mb: 16000,
      qemu_min_disk_size_gb: 21,
    })
    await flushPromises()
    const memory = limitRange(wrapper, 'RAM (MiB)')
    expect([memory.props('min'), memory.props('standard'), memory.props('max')]).toEqual([
      1000, 3000, 16000,
    ])

    await openDialog(wrapper)
    await setVcpus(wrapper, 'max', 6)
    await save(wrapper)

    expect(updateRunner).toHaveBeenCalledWith(
      'runner-1',
      expect.objectContaining({
        qemu_max_vcpus: 6,
        qemu_min_memory_mb: 1000,
        qemu_default_memory_mb: 3000,
        qemu_max_memory_mb: 16000,
        qemu_min_disk_size_gb: 21,
      }),
    )
  })
})
