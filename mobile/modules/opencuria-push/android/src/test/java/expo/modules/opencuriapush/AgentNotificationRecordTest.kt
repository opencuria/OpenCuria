package expo.modules.opencuriapush

import expo.modules.opencuriapush.AgentNotificationRecord.Action
import org.junit.Assert.assertEquals
import org.junit.Test

class AgentNotificationRecordTest {
  @Test
  fun showsAgentsAtWorkAndCancelsWithoutAny() {
    assertEquals(Action.SHOW, AgentNotificationRecord().actionFor(state(row())))
    assertEquals(Action.CANCEL, AgentNotificationRecord().actionFor(state()))
  }

  @Test
  fun ignoresAnOlderState() {
    assertEquals(Action.IGNORE, AgentNotificationRecord(NOW + 1).actionFor(state(row())))
    assertEquals(Action.IGNORE, AgentNotificationRecord(NOW + 1).actionFor(state()))
    // The app shows a run it just sent on top of the last state.
    assertEquals(Action.SHOW, AgentNotificationRecord(NOW).actionFor(state(row())))
  }

  @Test
  fun returnsAfterADismissalOnlyForANewRun() {
    // The run of `row` began a minute before NOW.
    val before = AgentNotificationRecord(updatedAt = NOW - 90_000, dismissed = true)
    val since = AgentNotificationRecord(updatedAt = NOW - 30_000, dismissed = true)
    assertEquals(Action.SHOW, before.actionFor(state(row())))
    assertEquals(Action.IGNORE, since.actionFor(state(row())))
    assertEquals(Action.CANCEL, since.actionFor(state()))
  }
}
