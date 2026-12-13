/** Run status of a calendar block and the icon that shows it. */
import { CircleAlert, CircleCheck, CircleMinus, CircleX, Loader2 } from '@lucide/vue'
import type { Component } from 'vue'
import type { CalendarBlock } from '@/lib/scheduleCalendar'

export interface StatusIcon {
  icon: Component
  class: string
  label: string
}

/** Worst status first, so a failing series stands out. */
const STATUS_RANK = ['error', 'interrupted', 'running', 'claimed', 'skipped', 'succeeded']

const RUNNING: StatusIcon = { icon: Loader2, class: 'animate-spin text-primary', label: 'Running' }

const STATUS_ICONS = new Map<string, StatusIcon>([
  ['succeeded', { icon: CircleCheck, class: 'text-success', label: 'Succeeded' }],
  ['error', { icon: CircleX, class: 'text-destructive', label: 'Failed' }],
  ['running', RUNNING],
  ['claimed', RUNNING],
  ['skipped', { icon: CircleMinus, class: 'text-muted-foreground', label: 'Skipped' }],
  ['interrupted', { icon: CircleAlert, class: 'text-warning', label: 'Interrupted' }],
])

/** The worst run status of a run block; null for planned blocks. */
export function runStatus(block: Pick<CalendarBlock, 'kind' | 'occurrences'>): string | null {
  if (block.kind !== 'run') return null
  const statuses: string[] = block.occurrences.map((item) => item.run?.status ?? '')
  return STATUS_RANK.find((status) => statuses.includes(status)) ?? statuses[0] ?? null
}

export function statusIcon(status: string | null): StatusIcon | null {
  return status === null ? null : (STATUS_ICONS.get(status) ?? null)
}
