/** Entries of the workspace image select: group headings and selectable images. */
import { imageOsBadge } from '@opencuria/chat-core/imageDefinitionLifecycle'
import type {
  WorkspaceImageOption,
  WorkspaceImageOptions,
} from '@opencuria/chat-core/workspaceCreation'
import type { ImageInstance, RunnerImageBuild } from '@opencuria/client/types/images'

export type SelectableImageOption = WorkspaceImageOption<RunnerImageBuild, ImageInstance>

export type ImageSelectEntry =
  | { type: 'group'; value: string; label: string }
  | {
      type: 'image'
      value: string
      label: string
      osBadge: string | null
      option: SelectableImageOption
    }

function imageEntries(options: SelectableImageOption[], marker: string): ImageSelectEntry[] {
  return options.map((option) => ({
    type: 'image',
    value: option.value,
    label: `${marker} ${option.label}`,
    osBadge: imageOsBadge(option.guestOs),
    option,
  }))
}

function section(heading: string, value: string, images: ImageSelectEntry[]): ImageSelectEntry[] {
  return images.length ? [{ type: 'group', value, label: heading }, ...images] : []
}

/** Organization images first, then captured images, each under its heading. */
export function imageSelectEntries(
  grouped: WorkspaceImageOptions<RunnerImageBuild, ImageInstance>,
): ImageSelectEntry[] {
  return [
    ...section(
      '── Organization Images ──────────────',
      '__group_definitions__',
      imageEntries(grouped.definitions, '●'),
    ),
    ...section(
      '── Captured Images ──────────────────',
      '__group_captured__',
      imageEntries(grouped.captured, '○'),
    ),
  ]
}
