/** What `CaptureTargetFields` exposes to the capture dialogs. */
import type { ImageCaptureInput } from '@opencuria/client/types/workspaces'

export interface CaptureTargetFieldsApi {
  /** A new image has a name, or an existing captured image is chosen. */
  isValid: boolean
  payload(): ImageCaptureInput
}
