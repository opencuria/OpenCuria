package expo.modules.opencuriapush

import expo.modules.opencuriapush.AgentActivityState.Phase
import expo.modules.opencuriapush.AgentActivityState.Steps
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class AgentActivityStateTest {
  @Test
  fun readsTheServersSnapshot() {
    val state = decode(snapshot(row(phase = "waiting_for_input"), row(steps = 2 to 7)))
    assertEquals("device", state?.deviceId)
    assertEquals(listOf(Phase.WAITING_FOR_INPUT, Phase.RUNNING), state?.runs?.map { it.phase })
    assertEquals(listOf(null, Steps(2, 7)), state?.runs?.map { it.steps })
    assertEquals(NOW, state?.updatedAt)
    assertEquals(NOW + 3_600_000, state?.staleAt)
    assertEquals(NOW - 60_000, state?.runs?.first()?.startedAt)
  }

  @Test
  fun leavesOutFinishedRuns() {
    val finished = row(phase = "completed").put("finishedAt", "2026-12-23T10:00:00Z")
    assertEquals(1, decode(snapshot(row(), finished))?.runs?.size)
  }

  @Test
  fun toleratesNewPhasesAndMissingTimes() {
    val row = row(phase = "dreaming", steps = 9 to 3)
    row.put("startedAt", JSONObject.NULL)
    val state = snapshot(row)
    state.remove("staleAt")
    val run = decode(state)?.runs?.single()
    assertEquals(Phase.RUNNING, run?.phase)
    assertEquals(Steps(3, 3), run?.steps)
    assertNull(run?.startedAt)
    assertNull(decode(state)?.staleAt)
  }

  @Test
  fun refusesAnythingElse() {
    assertNull(decode(JSONObject()))
    assertNull(decode(snapshot(JSONObject())))
  }

  @Test
  fun parsesTimesOfTheServerAndTheApp() {
    val whole = AgentActivityState.parseTime("2026-12-23T10:00:00Z")
    assertEquals(NOW, whole)
    assertEquals(NOW, AgentActivityState.parseTime("2026-12-23T11:00:00+01:00"))
    assertEquals(NOW + 123, AgentActivityState.parseTime("2026-12-23T10:00:00.123456+00:00"))
    assertEquals(NOW + 500, AgentActivityState.parseTime("2026-12-23T10:00:00.5Z"))
    assertNull(AgentActivityState.parseTime("yesterday"))
  }

  private fun decode(json: JSONObject) = AgentActivityState.decode(json)
}

// Shared with the other tests of the ongoing notification.

/** 2026-12-23T10:00:00Z, the `updatedAt` of [snapshot]. */
internal const val NOW = 1_798_020_000_000L

internal fun snapshot(vararg rows: JSONObject, activeCount: Int = rows.size): JSONObject =
  JSONObject()
    .put("organizationId", "organization")
    .put("deviceId", "device")
    .put("activeCount", activeCount)
    .put("finishedCount", 0)
    .put("activities", JSONArray(rows.toList()))
    .put("updatedAt", "2026-12-23T10:00:00.000000+00:00")
    .put("staleAt", "2026-12-23T11:00:00Z")
    .put("dismissedAt", JSONObject.NULL)

/** A row that began a minute before [NOW]. */
internal fun row(
  title: String = "Fix login",
  phase: String = "running",
  steps: Pair<Int, Int>? = null,
): JSONObject = JSONObject()
  .put("sessionId", "session")
  .put("workspaceId", "workspace")
  .put("title", title)
  .put("workspaceName", "backend")
  .put("phase", phase)
  .put("startedAt", "2026-12-23T09:59:00Z")
  .put("finishedAt", JSONObject.NULL)
  .put("stepsDone", steps?.first ?: JSONObject.NULL)
  .put("stepsTotal", steps?.second ?: JSONObject.NULL)

internal fun state(vararg rows: JSONObject, activeCount: Int = rows.size): AgentActivityState =
  checkNotNull(AgentActivityState.decode(snapshot(*rows, activeCount = activeCount)))
