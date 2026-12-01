import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type {
  Runner,
  RunnerSystemMetrics,
  RunnerStorageRuntime,
} from '@opencuria/client/types/runners'
import { RunnerStatus } from '@/types'
import { getRunnerMetricsHistory, getRunnerMetricsLatest } from '@/services/runners.api'
import RunnerResourceOverview from './RunnerResourceOverview.vue'

vi.mock('@/services/runners.api', () => ({
  getRunnerMetricsLatest: vi.fn(),
  getRunnerMetricsHistory: vi.fn(),
}))
const timestamp = '2026-10-03T00:00:00Z'
const runner = {
  id: 'a',
  status: RunnerStatus.ONLINE,
  qemu_max_active_vcpus: 8,
  qemu_max_active_memory_mb: null,
  qemu_max_active_disk_size_gb: 50,
  qemu_default_vcpus: 2,
  qemu_min_vcpus: 1,
  qemu_max_vcpus: 4,
  qemu_default_memory_mb: 4096,
  qemu_min_memory_mb: 1024,
  qemu_max_memory_mb: 8192,
  qemu_default_disk_size_gb: 50,
  qemu_min_disk_size_gb: 20,
  qemu_max_disk_size_gb: 100,
} as Runner
const sample: RunnerSystemMetrics = {
  runner_id: 'a',
  timestamp,
  cpu_usage_percent: 70,
  ram_used_bytes: 900,
  ram_total_bytes: 1000,
  disk_used_bytes: 200,
  disk_total_bytes: 1000,
}
const latest = vi.mocked(getRunnerMetricsLatest)
const history = vi.mocked(getRunnerMetricsHistory)
const mounted: ReturnType<typeof mount>[] = []
function overview(r = runner, runtimes: RunnerStorageRuntime[] = []) {
  const wrapper = mount(RunnerResourceOverview, { props: { runner: r, runtimes } })
  mounted.push(wrapper)
  return wrapper
}

describe('RunnerResourceOverview', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(timestamp))
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    latest.mockReset().mockResolvedValue(sample)
    history
      .mockReset()
      .mockResolvedValue([{ ...sample, timestamp: '2026-10-02T23:00:00Z' }, sample])
  })
  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount())
    vi.useRealTimers()
  })

  it('shows sampled values, semantic thresholds, free bytes and policy as caps', async () => {
    const wrapper = overview()
    await flushPromises()
    expect(wrapper.text()).toContain('70.0%')
    expect(wrapper.text()).toContain('100 B free')
    expect(wrapper.text()).toContain('800 B host disk free')
    expect(wrapper.find('.bg-warning').exists()).toBe(true)
    expect(wrapper.find('.bg-destructive').exists()).toBe(true)
    expect(wrapper.find('.bg-success').exists()).toBe(true)
    expect(wrapper.text()).toContain('High utilization')
    expect(wrapper.text()).toContain('Unlimited')
    expect(wrapper.find('svg[viewBox="0 0 100 100"]').exists()).toBe(true)
    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('QEMU caps'))!
      .trigger('click')
    expect(wrapper.text()).toContain('Default 2 vCPU · Min 1 · Max 4')
    expect(wrapper.text()).toContain('not actual usage or host capacity')
  })

  it('renders real zero separately from unknown denominator and nonfinite usage', async () => {
    latest.mockResolvedValueOnce({
      ...sample,
      cpu_usage_percent: 0,
      ram_total_bytes: 0,
      disk_used_bytes: NaN,
    })
    const wrapper = overview()
    await flushPromises()
    expect(wrapper.text()).toContain('0.0%')
    expect(wrapper.text()).toContain('Unknown')
    expect(wrapper.html()).not.toContain('NaN')
    expect(wrapper.html()).not.toContain('Infinity')
    expect(wrapper.text()).not.toContain('High utilization')
  })

  it('fetches last-known samples offline and mutes their utilization', async () => {
    const wrapper = overview({ ...runner, status: RunnerStatus.OFFLINE })
    await flushPromises()
    expect(latest).toHaveBeenCalledWith('a')
    expect(wrapper.text()).toContain('70.0%')
    expect(wrapper.text()).toContain('Offline')
    expect(wrapper.text()).toContain('Outdated')
    expect(wrapper.find('.bg-success').exists()).toBe(false)
    expect(wrapper.find('.bg-warning').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('High utilization')
  })

  it('emits timestamped usable samples and null when failed, stale or offline', async () => {
    const wrapper = overview()
    expect(wrapper.emitted('sample')?.slice(-1)[0]).toEqual([null])
    await flushPromises()
    expect(wrapper.emitted('sample')?.slice(-1)[0]).toEqual([sample])
    latest.mockRejectedValueOnce(new Error('network'))
    await vi.advanceTimersByTimeAsync(60_000)
    expect(wrapper.emitted('sample')?.slice(-1)[0]).toEqual([null])
    await vi.advanceTimersByTimeAsync(60_000)
    expect(wrapper.emitted('sample')?.slice(-1)[0]).toEqual([sample])
    await vi.advanceTimersByTimeAsync(60_000)
    expect(wrapper.emitted('sample')?.slice(-1)[0]).toEqual([null])
    await wrapper.setProps({ runner: { ...runner, status: RunnerStatus.OFFLINE } })
    expect(wrapper.emitted('sample')?.slice(-1)[0]).toEqual([null])
  })

  it('announces missing data and offers an accessible retry', async () => {
    latest.mockRejectedValueOnce(new Error('network'))
    const wrapper = overview()
    await flushPromises()
    expect(wrapper.find('[aria-live="polite"]').text()).toContain(
      'Host sample could not be refreshed',
    )
    const retry = wrapper.findAll('button').find((button) => button.text() === 'Retry')!
    await retry.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('70.0%')
    expect(latest).toHaveBeenCalledTimes(2)
  })
})
