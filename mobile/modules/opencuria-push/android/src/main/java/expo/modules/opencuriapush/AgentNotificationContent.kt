package expo.modules.opencuriapush

import expo.modules.opencuriapush.AgentActivityState.Phase
import expo.modules.opencuriapush.AgentActivityState.Run
import java.net.URLEncoder

/** What the ongoing notification says. The first run leads, as on iOS. */
internal class AgentNotificationContent private constructor(
  private val state: AgentActivityState,
  private val lead: Run,
) {
  val title = lead.title
  val text = listOf(status(lead), lead.workspaceName).filter(String::isNotEmpty).joinToString(" · ")

  /** The progress of the lead while it works. */
  val steps = lead.steps?.takeIf { lead.phase == Phase.RUNNING }

  /** Since when the lead has been working: a clock counts up from here. */
  val runningSince = lead.startedAt?.takeIf { lead.phase == Phase.RUNNING }

  /** Asks the user to act, short enough for the status bar. */
  val callToAct = when (lead.phase) {
    Phase.RUNNING -> null
    Phase.WAITING_FOR_APPROVAL -> "Review"
    Phase.WAITING_FOR_INPUT -> "Answer"
  }

  /** The other runs, one per line. */
  val others: List<String> = state.runs.drop(1).map { "${it.title} · ${status(it)}" } +
    listOfNotNull(
      (state.activeCount - state.runs.size).takeIf { it > 0 }?.let { "+$it more" },
    )

  /** Opens the lead's chat (`targetFromLink` in the app). */
  val link: String = "opencuria:///?" + listOf(
    "deviceId" to state.deviceId,
    "organizationId" to state.organizationId,
    "workspaceId" to lead.workspaceId,
    "sessionId" to lead.sessionId,
  ).joinToString("&") { (key, value) -> "$key=${URLEncoder.encode(value, "UTF-8")}" }

  companion object {
    /** Null when no agent is at work. */
    fun of(state: AgentActivityState): AgentNotificationContent? =
      state.runs.firstOrNull()?.let { AgentNotificationContent(state, it) }

    private fun status(run: Run): String = when (run.phase) {
      Phase.RUNNING -> run.steps?.let {
        "Step ${minOf(it.done + 1, it.total)} of ${it.total}"
      } ?: "Working"
      Phase.WAITING_FOR_APPROVAL -> "Needs your approval"
      Phase.WAITING_FOR_INPUT -> "Has a question"
    }
  }
}
