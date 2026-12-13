/** Props and events a rendered harness message shares with the chat that lists it. */

/** How a message renders inside the chat. */
export interface HarnessMessageDisplay {
  /** Brief user-goal recap, shown quietly under the final answer. */
  summary?: string | undefined
  /** Hide edit/fork actions (read-only workspace or subagent session). */
  disabled?: boolean
  /** The session is running: fork is hidden, edit reruns after a stop confirmation. */
  busy?: boolean
}

/** Events of a message; the chat container forwards them. */
export interface HarnessMessageEvents {
  openSubtask: [childSessionId: string]
  edit: [messageId: string, text: string, selection: { model: string; effort: string }]
  fork: [messageId: string]
}
