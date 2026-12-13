/** How the workspace selection shows one credential a plugin needs. */
import type { Credential } from '@opencuria/client/types/credentials'
import type { PluginCredentialRequirement } from '@opencuria/chat-core/plugins'

export interface RequirementView {
  requirement: PluginCredentialRequirement
  /** Required and neither fixed by the plugin nor attached to the workspace. */
  missing: boolean
  /** Connected credentials of the requirement's service. */
  choices: Credential[]
  /** The attached choice, if any. */
  attachedId: string | null
  /** OAuth credentials of the service that need to sign in again. */
  disconnected: { credential: Credential; manageable: boolean }[]
}
