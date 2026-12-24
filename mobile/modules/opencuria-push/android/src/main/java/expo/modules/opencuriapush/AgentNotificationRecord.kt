package expo.modules.opencuriapush

/** What the phone remembers about one account's ongoing notification. */
internal data class AgentNotificationRecord(
  /** The server's time of the last state shown. */
  val updatedAt: Long = 0,
  /** Whether the user swiped that state away. */
  val dismissed: Boolean = false,
) {
  enum class Action { IGNORE, SHOW, CANCEL }

  /**
   * What to do with a state: messages may arrive out of order, and what the
   * user swiped away returns only for a run that began after it. All times are
   * the server's, so the phone's clock doesn't matter.
   */
  fun actionFor(state: AgentActivityState): Action = when {
    state.updatedAt < updatedAt -> Action.IGNORE
    state.runs.isEmpty() -> Action.CANCEL
    dismissed && state.runs.none { (it.startedAt ?: 0) > updatedAt } -> Action.IGNORE
    else -> Action.SHOW
  }
}
