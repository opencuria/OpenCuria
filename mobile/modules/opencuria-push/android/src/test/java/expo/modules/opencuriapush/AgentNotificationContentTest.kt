package expo.modules.opencuriapush

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class AgentNotificationContentTest {
  @Test
  fun showsTheProgressOfARunningAgent() {
    val content = content(state(row(steps = 2 to 7)))
    assertEquals("Fix login", content.title)
    assertEquals("Step 3 of 7 · backend", content.text)
    assertEquals(NOW - 60_000, content.runningSince)
    assertNull(content.callToAct)
    assertEquals(emptyList<String>(), content.others)
  }

  @Test
  fun asksTheUserToActInsteadOfCounting() {
    val approval = content(state(row(phase = "waiting_for_approval", steps = 2 to 7)))
    assertEquals("Needs your approval · backend", approval.text)
    assertEquals("Review", approval.callToAct)
    assertNull(approval.runningSince)
    assertNull(approval.steps)
    assertEquals("Answer", content(state(row(phase = "waiting_for_input"))).callToAct)
  }

  @Test
  fun listsTheOtherAgents() {
    val rows = arrayOf(row(), row("Write docs", steps = 7 to 7), row("Deploy"))
    val expected = listOf("Write docs · Step 7 of 7", "Deploy · Working")
    assertEquals(expected, content(state(*rows)).others)
    assertEquals(expected + "+2 more", content(state(*rows, activeCount = 5)).others)
  }

  @Test
  fun opensTheLeadsChat() {
    assertEquals(
      "opencuria:///?deviceId=device&organizationId=organization" +
        "&workspaceId=workspace&sessionId=session",
      content(state(row())).link,
    )
  }

  @Test
  fun saysNothingAboutAWorkspaceItDoesNotKnowYet() {
    assertEquals("Working", content(state(row().put("workspaceName", ""))).text)
  }

  @Test
  fun isEmptyWithoutAgents() {
    assertNull(AgentNotificationContent.of(state()))
  }

  private fun content(state: AgentActivityState) =
    checkNotNull(AgentNotificationContent.of(state))
}
