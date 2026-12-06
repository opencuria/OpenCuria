import type { ClassValue } from 'clsx'
import { clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs))
}

/**
 * `T` without `undefined` values: keys that may hold `undefined` become optional
 * keys without it, every other key stays as it is.
 */
export type DefinedProps<T> = {
  [K in keyof T as undefined extends T[K] ? K : never]?: Exclude<T[K], undefined>
} & {
  [K in keyof T as undefined extends T[K] ? never : K]: T[K]
}

/**
 * Drop the keys whose value is `undefined`.
 *
 * Vue reads every optional prop a parent leaves out as `undefined`; components
 * that declare their optional props without `| undefined` (reka-ui, VueUse
 * options) take absent keys instead. A child prop that is `undefined` and one
 * that is absent resolve to the same default, so forwarding is unchanged.
 */
export function definedProps<T extends object>(props: T): DefinedProps<T>
export function definedProps(props: object): object {
  return Object.fromEntries(Object.entries(props).filter(([, value]) => value !== undefined))
}

/** The message of a thrown `Error`, else `fallback` (rejections may carry any value). */
export function errorMessage(error: unknown, fallback = 'Unknown error'): string {
  return error instanceof Error ? error.message : fallback
}

/**
 * Format an ISO date string for display.
 */
export function formatDate(date: string | null | undefined): string {
  if (!date) return '—'
  return new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(new Date(date))
}

/**
 * Format a relative time string (e.g. "3 minutes ago").
 */
export function formatRelativeTime(date: string | null | undefined): string {
  if (!date) return '—'
  const now = Date.now()
  const then = new Date(date).getTime()
  const diffSec = Math.floor((now - then) / 1000)

  if (diffSec < 0) {
    const absDiffSec = Math.abs(diffSec)
    if (absDiffSec < 60) return 'in under a minute'
    if (absDiffSec < 3600) return `in ${String(Math.floor(absDiffSec / 60))}m`
    if (absDiffSec < 86400) return `in ${String(Math.floor(absDiffSec / 3600))}h`
    return `in ${String(Math.floor(absDiffSec / 86400))}d`
  }
  if (diffSec < 60) return 'just now'
  if (diffSec < 3600) return `${String(Math.floor(diffSec / 60))}m ago`
  if (diffSec < 86400) return `${String(Math.floor(diffSec / 3600))}h ago`
  return `${String(Math.floor(diffSec / 86400))}d ago`
}
