import { describe, expect, it } from 'vitest'
import type { ScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks'
import { buildScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks.fixtures'
import { runStatus, statusIcon } from './scheduleBlockStatus'
import type { CalendarOccurrence } from '@/lib/scheduleCalendar'

function runBlock(...statuses: ScheduledTaskRun['status'][]) {
  const occurrences: CalendarOccurrence[] = statuses.map((status, index) => ({
    taskId: 'task-1',
    at: new Date(Date.UTC(2026, 10, 16, 9, index)),
    kind: 'run',
    run: buildScheduledTaskRun({ status }),
  }))
  return { kind: 'run' as const, occurrences }
}

describe('scheduleBlockStatus', () => {
  it('ranks the worst run status first and ignores planned blocks', () => {
    expect(runStatus(runBlock('succeeded', 'error', 'running'))).toBe('error')
    expect(runStatus(runBlock('succeeded'))).toBe('succeeded')
    expect(runStatus({ kind: 'planned', occurrences: [] })).toBeNull()
  })

  it('maps statuses to icons and labels', () => {
    expect(statusIcon('claimed')?.label).toBe('Running')
    expect(statusIcon('error')?.class).toBe('text-destructive')
    expect(statusIcon('queued')).toBeNull()
    expect(statusIcon(null)).toBeNull()
  })
})
