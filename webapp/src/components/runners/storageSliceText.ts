/** Size and share texts of the storage chart's slices. */
import { formatStorageBytes } from '@opencuria/chat-core/workspaceDisk'
import type { StorageSlice } from '@/lib/runnerStorageChart'

/** A legend group: an image with its workspaces, or Other / Free. */
export interface StorageLegendGroup extends StorageSlice {
  children: StorageSlice[]
  color: string
  description: string
}

/** Share of the measured capacity, one decimal. */
export function slicePercent(bytes: number, capacity: number): string {
  return capacity > 0 ? `${((bytes / capacity) * 100).toFixed(1)}%` : 'Unknown'
}

/** Allocated bytes; unmeasured allocations make the value partial or unknown. */
export function sliceBytes(slice: StorageSlice): string {
  if (slice.unknown && !slice.bytes) return 'Unknown'
  return `${formatStorageBytes(slice.bytes)}${slice.unknown ? ' · partial' : ''}`
}
