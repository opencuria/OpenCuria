/** How the dependency map describes, matches and connects its nodes. */
import type { VmSystemMetrics } from '@opencuria/client/types/runners'
import { generationLabel, runnerStateClass, runnerStateLabel } from '@/lib/runnerPresentation'
import type { RunnerTopologyNode } from '@/lib/runnerTopology'

/** Every identifier a search term can match on a node. */
function searchableValues(node: RunnerTopologyNode): (string | undefined)[] {
  const storageIds =
    node.storage?.resources.flatMap((resource) => [resource.physical_id, ...resource.aliases]) ?? []
  return [
    node.label,
    node.resource?.physical_id,
    ...(node.resource?.aliases ?? []),
    ...storageIds,
    node.generation?.id,
    node.generation?.runner_ref,
    node.workspace?.id,
  ]
}

/** `term` is lower case and trimmed. */
export function nodeMatches(node: RunnerTopologyNode, term: string): boolean {
  return searchableValues(node).some((value) => value?.toLowerCase().includes(term))
}

/** Storage-less, image-less resources (logs, sockets, ...) form their own column. */
export function isOtherNode(node: RunnerTopologyNode): boolean {
  return !node.storage && !node.generation
}

/** Unresolved targets with an owner stay visible: they need attention. */
export function needsAttention(node: RunnerTopologyNode): boolean {
  return node.unresolved === true && node.unassigned !== true
}

export function nodeSemantic(node: RunnerTopologyNode): string {
  if (node.unresolved) return 'Unresolved target'
  if (node.generation) return generationLabel(node.generation)
  const kind = node.resource?.kind.replace(/_/g, ' ')
  if (kind) return kind
  return node.workspace ? 'Logical workspace' : 'Generation · unconfirmed resource'
}

/** The first value that is set and not empty. */
function firstFilled(...values: (string | null | undefined)[]): string | undefined {
  return values.find((value) => value !== undefined && value !== null && value !== '') ?? undefined
}

export function nodeObserved(node: RunnerTopologyNode): string {
  return (
    firstFilled(
      node.resource?.state,
      node.workspace?.observed_state,
      node.generation?.observed_state,
    ) ?? 'unknown'
  )
}

export function nodeLifecycle(node: RunnerTopologyNode): string | undefined {
  const workspaceStatus = node.column === 0 ? node.workspace?.status : undefined
  return firstFilled(node.generation?.status, workspaceStatus)
}

/** The lifecycle the backend expects differs from what the runner observed. */
export function nodeMismatch(node: RunnerTopologyNode): boolean {
  const lifecycle = nodeLifecycle(node)
  return Boolean(lifecycle) && runnerStateLabel(lifecycle) !== runnerStateLabel(nodeObserved(node))
}

const HEALTHY_STATES = ['running', 'ready', 'present', 'available']

/** Dot colour for an observed state; only a recent observation counts as healthy. */
export function observedDotClass(observed: string, recent: boolean): string {
  if (recent && HEALTHY_STATES.includes(observed)) return 'bg-success'
  const tone = runnerStateClass(observed)
  if (tone.includes('text-destructive')) return 'bg-destructive'
  return tone.includes('text-warning') ? 'bg-warning' : 'bg-muted-foreground/50'
}

interface VmSample {
  cpu_usage_percent: number
  ram_used_bytes: number
  ram_total_bytes: number
}

function plausibleSample(cpu: number, used: number, total: number): boolean {
  const finite = [cpu, used, total].every(Number.isFinite)
  return finite && cpu >= 0 && cpu <= 100 && total > 0 && used >= 0 && used <= total
}

function runningVmMetrics(
  node: RunnerTopologyNode,
  metrics: Record<string, VmSystemMetrics> | undefined,
): VmSystemMetrics | undefined {
  if (node.column !== 0 || node.resource?.state !== 'running' || !node.workspace) return undefined
  return metrics?.[node.workspace.id]
}

/** CPU and RAM of a running workspace VM, when the runner could read all three counters. */
export function vmSample(
  node: RunnerTopologyNode,
  metrics: Record<string, VmSystemMetrics> | undefined,
): VmSample | null {
  const sample = runningVmMetrics(node, metrics)
  if (!sample) return null
  const { cpu_usage_percent: cpu, ram_used_bytes: used, ram_total_bytes: total } = sample
  if (cpu === undefined || used === undefined || total === undefined) return null
  if (!plausibleSample(cpu, used, total)) return null
  return { cpu_usage_percent: cpu, ram_used_bytes: used, ram_total_bytes: total }
}

/** Horizontal anchor x of an edge end: right side unless it points backwards. */
function anchorX(rect: DOMRect, useRight: boolean): number {
  return useRight ? rect.right : rect.left
}

/** SVG path of an edge between two node boxes, relative to `root`. */
export function edgeCurve(from: DOMRect, to: DOMRect, root: DOMRect): string {
  const forward = to.left > from.left
  const sameColumn = Math.abs(to.left - from.left) < 1
  const x1 = anchorX(from, sameColumn || forward) - root.left
  const x2 = anchorX(to, sameColumn || !forward) - root.left
  const y1 = from.top + from.height / 2 - root.top
  const y2 = to.top + to.height / 2 - root.top
  const bend = sameColumn ? 22 : Math.max(20, Math.abs(x2 - x1) / 2)
  const direction = sameColumn || forward ? 1 : -1
  const c1 = x1 + bend * direction
  const c2 = x2 - (sameColumn ? -bend : bend) * direction
  return `M ${String(x1)} ${String(y1)} C ${String(c1)} ${String(y1)}, ${String(c2)} ${String(y2)}, ${String(x2)} ${String(y2)}`
}
