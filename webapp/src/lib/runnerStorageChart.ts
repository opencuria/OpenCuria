import {
  physicalTargets,
  walk,
  type RunnerTopology,
  type RunnerTopologyNode,
} from './runnerTopology'
import type { RunnerStorageResource, RunnerStorageRuntime } from '@opencuria/client/types/runners'

export interface StorageSlice {
  key: string
  label: string
  bytes: number
  node?: RunnerTopologyNode
  unknown?: boolean
}
interface StorageGroup extends StorageSlice {
  children: StorageSlice[]
}
export interface RunnerStorageChart {
  capacity: number
  free: number
  other: number
  filesystemCount: number
  groups: StorageGroup[]
  unknownCount: number
  stale: boolean
  unavailable: string | null
}

type Filesystem = RunnerStorageRuntime['filesystems'][number]

interface FilesystemMeasure {
  capacity: number
  used: number
  available: number
}

/** The slice and image group a resource's bytes count towards. */
interface Owner {
  node: RunnerTopologyNode
  group: StorageGroup
}

/** Hardlink aliases of one file on one filesystem. */
interface FileAliases {
  filesystem: FilesystemMeasure
  resources: RunnerStorageResource[]
}

/** What the base image of a workspace is looked up in. */
interface Ancestry {
  graph: RunnerTopology
  byKey: Map<string, RunnerTopologyNode>
  imageKeys: Set<string>
  images: RunnerTopologyNode[]
}

const NO_INVENTORY = 'No QEMU storage inventory available.'
const NO_FILESYSTEMS = 'Filesystem measurements unavailable. Refresh inventory.'
const NO_FILESYSTEM_ID = 'Refresh inventory to measure distinct filesystems and file allocations.'
const INCONSISTENT_FILESYSTEM =
  'Filesystem measurements are incomplete or inconsistent. Refresh inventory.'
const FILESYSTEM_CHANGED = 'Filesystem measurements changed during inventory. Refresh inventory.'
const NO_FILE_IDENTITY = 'File identities unavailable. Refresh inventory.'
const MISSING_FILESYSTEM = 'A resource filesystem is missing from the inventory. Refresh inventory.'
const ALLOCATION_CHANGED =
  'File allocation measurements changed during inventory. Refresh inventory.'
const ALLOCATIONS_EXCEED_USAGE =
  'File allocations exceed filesystem usage. Shared extents or inconsistent measurements prevent an additive breakdown.'

/** Resource kinds that are files with an allocation of their own. */
const FILE_KINDS = new Set(['disk', 'image', 'file'])

const validBytes = (value: number | null | undefined): value is number =>
  value != null && Number.isSafeInteger(value) && value >= 0

function measureOf(fs: Filesystem): FilesystemMeasure | null {
  const { capacity_bytes: capacity, used_bytes: used, available_bytes: available } = fs
  if (!validBytes(capacity) || !capacity || !validBytes(used) || !validBytes(available)) return null
  return used + available > capacity ? null : { capacity, used, available }
}

function sameMeasure(a: FilesystemMeasure, b: FilesystemMeasure): boolean {
  return a.capacity === b.capacity && a.used === b.used && a.available === b.available
}

function isUnresolvedTarget(node: RunnerTopologyNode | undefined): boolean {
  return !node || node.unresolved === true || node.resource?.kind === 'unknown'
}

/**
 * The image group a workspace grows from: the one image its physical backing chain
 * reaches, else the image instance it was created from. Unresolved links leave it open.
 */
function baseImageOf(node: RunnerTopologyNode, ancestry: Ancestry): string | undefined {
  const { graph, byKey, imageKeys } = ancestry
  // An unidentified backing image is not evidence of its ancestor being the direct base.
  const stops = (key: string) => imageKeys.has(key) || byKey.get(key)?.resource?.kind === 'image'
  const reached = walk([node.key], (key) =>
    key !== node.key && stops(key) ? [] : physicalTargets(graph.edges, key),
  )
  reached.delete(node.key)
  if ([...reached].some((key) => isUnresolvedTarget(byKey.get(key)))) return undefined
  const found = [...reached].filter((key) => imageKeys.has(key))
  if (found.length) return found.length === 1 ? found[0] : undefined
  const pin = node.workspace?.base_image_instance_id
  return ancestry.images.find((image) => image.generation?.id === pin)?.key
}

function bySizeThenKey(a: StorageGroup, b: StorageGroup): number {
  return b.bytes - a.bytes || a.key.localeCompare(b.key)
}

function byGenerationThenLabel(a: StorageSlice, b: StorageSlice): number {
  return (
    Number(!!b.node?.generation) - Number(!!a.node?.generation) || a.label.localeCompare(b.label)
  )
}

/** Builds the chart in steps; each step returns the reason it is unavailable, or null. */
class StorageChartBuilder {
  readonly chart: RunnerStorageChart
  private readonly filesystems = new Map<string, FilesystemMeasure>()
  private readonly groups = new Map<string, StorageGroup>()
  private readonly slices = new Map<string, StorageSlice>()
  private readonly owners = new Map<RunnerStorageResource, Owner>()
  private readonly files = new Map<string, FileAliases>()
  private readonly allocated = new Map<FilesystemMeasure, number>()

  constructor(
    private readonly scans: RunnerStorageRuntime[],
    private readonly graph: RunnerTopology,
  ) {
    this.chart = {
      capacity: 0,
      free: 0,
      other: 0,
      filesystemCount: 0,
      groups: [],
      unknownCount: 0,
      stale: scans.some((runtime) => !runtime.fresh),
      unavailable: null,
    }
  }

  build(): string | null {
    if (!this.scans.length) return NO_INVENTORY
    const measurement = this.measureFilesystems()
    if (measurement) return measurement
    this.assignSlices()
    const problem = this.collectFiles() ?? this.allocateFiles() ?? this.checkUsage()
    if (!problem) this.finish()
    return problem
  }

  private addFilesystem(fs: Filesystem): string | null {
    if (!fs.filesystem_id) return NO_FILESYSTEM_ID
    const measure = measureOf(fs)
    if (!measure) return INCONSISTENT_FILESYSTEM
    const previous = this.filesystems.get(fs.filesystem_id)
    if (!previous) this.filesystems.set(fs.filesystem_id, measure)
    else if (!sameMeasure(previous, measure)) return FILESYSTEM_CHANGED
    return null
  }

  private measureFilesystems(): string | null {
    for (const scan of this.scans) {
      if (!scan.filesystems.length) return NO_FILESYSTEMS
      for (const fs of scan.filesystems) {
        const problem = this.addFilesystem(fs)
        if (problem) return problem
      }
    }
    this.chart.filesystemCount = this.filesystems.size
    for (const fs of this.filesystems.values()) {
      this.chart.capacity += fs.capacity
      this.chart.free += fs.available
    }
    return null
  }

  private addSlice(
    node: RunnerTopologyNode,
    group: StorageGroup,
    resources: RunnerStorageResource[],
  ): void {
    const slice = { key: node.key, label: node.label, bytes: 0, node, unknown: !resources.length }
    if (!resources.length) this.chart.unknownCount++
    this.slices.set(node.key, slice)
    group.children.push(slice)
    for (const resource of resources) this.owners.set(resource, { node, group })
  }

  /** Each image is a group with its own file; workspaces join their base image's group. */
  private assignSlices(): void {
    const images = this.graph.nodes.filter(
      (node) =>
        node.column === 2 &&
        node.generation?.status !== 'deleted' &&
        node.resource?.kind !== 'build_cache',
    )
    for (const node of images) {
      this.groups.set(node.key, { key: node.key, label: node.label, bytes: 0, node, children: [] })
    }
    for (const image of images) {
      const group = this.groups.get(image.key)
      if (group) this.addSlice(image, group, image.resource ? [image.resource] : [])
    }
    const ancestry = {
      graph: this.graph,
      byKey: new Map(this.graph.nodes.map((node) => [node.key, node])),
      imageKeys: new Set(this.groups.keys()),
      images,
    }
    for (const node of this.graph.nodes.filter((candidate) => candidate.column === 0)) {
      const groupKey = baseImageOf(node, ancestry)
      const group = groupKey ? this.groups.get(groupKey) : undefined
      if (group) this.addSlice(node, group, node.storage?.resources ?? [])
    }
  }

  private markUnknown(owner: Owner | undefined): void {
    const slice = owner ? this.slices.get(owner.node.key) : undefined
    if (slice) slice.unknown = true
  }

  private collectFile(resource: RunnerStorageResource): string | null {
    if (!FILE_KINDS.has(resource.kind)) return null
    const owner = this.owners.get(resource)
    const measured = validBytes(resource.allocated_bytes)
    if (!measured) {
      this.chart.unknownCount++
      this.markUnknown(owner)
    }
    if (!resource.filesystem_id || !resource.file_identity) {
      return owner && measured ? NO_FILE_IDENTITY : null
    }
    const filesystem = this.filesystems.get(resource.filesystem_id)
    if (!filesystem) return MISSING_FILESYSTEM
    const key = JSON.stringify([resource.filesystem_id, resource.file_identity])
    const aliases = this.files.get(key) ?? { filesystem, resources: [] }
    aliases.resources.push(resource)
    this.files.set(key, aliases)
    return null
  }

  /** Reconcile all hardlink aliases, including unknown measurements, before attributing bytes. */
  private collectFiles(): string | null {
    for (const scan of this.scans) {
      for (const resource of scan.resources) {
        const problem = this.collectFile(resource)
        if (problem) return problem
      }
    }
    return null
  }

  /** A file counts once, for its one owner; shared or unowned aliases stay unknown. */
  private allocateFile({ filesystem, resources }: FileAliases): string | null {
    const assignments = resources.map((item) => this.owners.get(item))
    const [owner] = assignments
    if (!owner || assignments.some((item) => item?.node.key !== owner.node.key)) {
      for (const assignment of assignments) this.markUnknown(assignment)
      return null
    }
    const [bytes, ...others] = resources.map((item) => item.allocated_bytes).filter(validBytes)
    if (bytes === undefined) return null
    if (others.some((other) => other !== bytes)) return ALLOCATION_CHANGED
    this.allocated.set(filesystem, (this.allocated.get(filesystem) ?? 0) + bytes)
    const slice = this.slices.get(owner.node.key)
    if (slice) slice.bytes += bytes
    owner.group.bytes += bytes
    return null
  }

  private allocateFiles(): string | null {
    for (const aliases of this.files.values()) {
      const problem = this.allocateFile(aliases)
      if (problem) return problem
    }
    return null
  }

  private checkUsage(): string | null {
    for (const [filesystem, allocated] of this.allocated) {
      if (allocated > filesystem.used) return ALLOCATIONS_EXCEED_USAGE
    }
    return null
  }

  private finish(): void {
    const groups = [...this.groups.values()].sort(bySizeThenKey)
    for (const group of groups) {
      group.unknown = group.children.some((child) => child.unknown)
      group.children.sort(byGenerationThenLabel)
    }
    this.chart.groups = groups
    const grouped = groups.reduce((sum, group) => sum + group.bytes, 0)
    this.chart.other = this.chart.capacity - this.chart.free - grouped
  }
}

/** Partition QEMU file allocations, never guest capacity or overlapping image sizes. */
export function buildRunnerStorageChart(
  runtimes: RunnerStorageRuntime[],
  graph: RunnerTopology,
): RunnerStorageChart {
  const builder = new StorageChartBuilder(runtimes, graph)
  const unavailable = builder.build()
  return unavailable ? { ...builder.chart, groups: [], unavailable } : builder.chart
}

/** SVG annular sector; full circles use two arcs instead of a degenerate single arc. */
export function storageRingPath(
  inner: number,
  outer: number,
  start: number,
  sweep: number,
): string {
  const point = (radius: number, angle: number) => {
    const radians = ((angle - 90) * Math.PI) / 180
    return `${(160 + radius * Math.cos(radians)).toFixed(4)} ${(160 + radius * Math.sin(radians)).toFixed(4)}`
  }
  const span = Math.min(360, Math.max(0, sweep))
  if (!span) return ''
  if (span >= 359.9999) {
    const mid = start + 180
    return `M ${point(outer, start)} A ${String(outer)} ${String(outer)} 0 1 1 ${point(outer, mid)} A ${String(outer)} ${String(outer)} 0 1 1 ${point(outer, start)} L ${point(inner, start)} A ${String(inner)} ${String(inner)} 0 1 0 ${point(inner, mid)} A ${String(inner)} ${String(inner)} 0 1 0 ${point(inner, start)} Z`
  }
  const large = span > 180 ? '1' : '0'
  return `M ${point(outer, start)} A ${String(outer)} ${String(outer)} 0 ${large} 1 ${point(outer, start + span)} L ${point(inner, start + span)} A ${String(inner)} ${String(inner)} 0 ${large} 0 ${point(inner, start)} Z`
}
