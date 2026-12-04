/**
 * Minimum, default and maximum of one per-workspace runner resource. The
 * three stay ordered while the user drags any of them; memory and disk snap
 * to their step.
 */
import { reactive, watch } from 'vue'

export interface LimitRange {
  min: number
  standard: number
  max: number
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max)
}

function snap(value: number, step: number): number {
  return Math.max(step, Math.round(value / step) * step)
}

function usable(value: number): boolean {
  return Number.isFinite(value) && value > 0
}

/**
 * `snapStep` null keeps values as typed (vCPU counts). The range starts at
 * `initial` as given: only values that change later are snapped and ordered,
 * so stored limits off the step show as stored until they change.
 */
export function useLimitRange(snapStep: number | null, initial: LimitRange): LimitRange {
  const range = reactive<LimitRange>({ ...initial })
  const fit = (value: number): number => (snapStep === null ? value : snap(value, snapStep))

  watch(
    () => range.min,
    (value) => {
      if (!usable(value)) return
      range.min = fit(value)
      if (range.standard < range.min) range.standard = range.min
      if (range.max < range.min) range.max = range.min
    },
  )
  watch(
    () => range.max,
    (value) => {
      if (!usable(value)) return
      range.max = fit(value)
      if (range.standard > range.max) range.standard = range.max
      if (range.min > range.max) range.min = range.max
    },
  )
  watch(
    () => range.standard,
    (value) => {
      if (!usable(value)) return
      range.standard = fit(clamp(value, range.min, range.max))
    },
  )
  return range
}

/** Positive bounds with the default between them. */
export function isLimitRangeValid(range: LimitRange): boolean {
  return (
    range.min > 0 &&
    range.max >= range.min &&
    range.standard >= range.min &&
    range.standard <= range.max
  )
}
