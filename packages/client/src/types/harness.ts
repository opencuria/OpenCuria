/** Chat timelines and organization agent settings. */

import type {
  HarnessId,
  HarnessMessage,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessSession,
  HarnessSessionMode,
  HarnessSteer,
  HarnessTodo,
} from "@opencuria/chat-core/harness";

export interface ProviderConfig {
  small_model: string;
  small_effort: string;
  /** Organization speech default. Empty uses the connected provider default. */
  speech_model?: string;
  /** Dictation text editor. Empty inherits Small Model, then Build. */
  voice_cleanup_model?: string;
}

export type ProviderConfigInput = Partial<ProviderConfig>;

export interface ChatGptOAuthStart {
  flow_id: string;
  user_code: string;
  verification_url: string;
  /** Seconds between status polls. */
  interval: number;
  expires_in: number;
}

export interface ChatGptOAuthStartInput {
  label?: string;
  shared?: boolean;
  /** Reconnect this existing account. */
  account_id?: string;
}

/** Org-wide nesting limit for subagents (default 2). */
export interface SubagentConfig {
  max_depth: number;
}

/** Org-wide Computer Use limits and optional desktop recording. */
export interface ComputerUseConfig {
  max_steps: number;
  enable_recording: boolean;
  screenshot_max_dimension: number;
}

export interface RecentModelUsage {
  model: string;
  effort: string;
  harness_id: HarnessId;
  mode: HarnessSessionMode;
  last_used_at: string;
}

export interface HarnessTimeline {
  session: HarnessSession;
  messages: HarnessMessage[];
  permissions: HarnessPermissionRequest[];
  questions: HarnessQuestionRequest[];
  /** Queued (not yet delivered) steers. */
  steers: HarnessSteer[];
  /** Messages scheduled for later. */
  scheduled_messages: HarnessScheduledMessage[];
  /** Messages preceding the returned ones. */
  older_count: number;
  todos: HarnessTodo[];
}

/**
 * Messages a timeline request returns, by message position. `limit` keeps the
 * newest ones of the range from `since` (inclusive) to `before` (exclusive).
 */
export interface HarnessTimelineRange {
  limit?: number;
  before?: number;
  since?: number;
}
