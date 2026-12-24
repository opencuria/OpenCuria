package expo.modules.opencuriapush

import org.json.JSONException
import org.json.JSONObject
import java.text.ParseException
import java.text.SimpleDateFormat
import java.util.Locale

/**
 * The user's agents at work, as the server sends them (`ActivitySnapshotOut`).
 *
 * Unknown fields are ignored and fields added later are optional: the server
 * and the app are updated independently.
 */
internal data class AgentActivityState(
  val organizationId: String,
  val deviceId: String,
  /** Running and waiting runs, including those without a row. */
  val activeCount: Int,
  /** The ones that need the user first. */
  val runs: List<Run>,
  /** When the server read this state; orders states. */
  val updatedAt: Long,
  /** When the state is too old to trust, unless another one arrives. */
  val staleAt: Long?,
) {
  enum class Phase { RUNNING, WAITING_FOR_APPROVAL, WAITING_FOR_INPUT }

  /** One conversation's current run; its times are in milliseconds. */
  data class Run(
    val sessionId: String,
    val workspaceId: String,
    val title: String,
    val workspaceName: String,
    val phase: Phase,
    val startedAt: Long?,
    val steps: Steps?,
  )

  /** The agent's to-do list: finished steps and all steps. */
  data class Steps(val done: Int, val total: Int)

  companion object {
    /** Reads the server's snapshot; null for anything else. */
    fun decode(json: JSONObject): AgentActivityState? = try {
      val rows = json.getJSONArray("activities")
      AgentActivityState(
        organizationId = json.getString("organizationId"),
        deviceId = json.getString("deviceId"),
        activeCount = json.getInt("activeCount"),
        runs = (0 until rows.length()).mapNotNull { run(rows.getJSONObject(it)) },
        updatedAt = json.text("updatedAt")?.let(::parseTime) ?: 0,
        staleAt = json.text("staleAt")?.let(::parseTime),
      )
    } catch (_: JSONException) {
      null
    }

    /** A run that is still going; an alert tells that one finished. */
    private fun run(row: JSONObject): Run? {
      if (row.text("finishedAt") != null) return null
      return Run(
        sessionId = row.getString("sessionId"),
        workspaceId = row.getString("workspaceId"),
        title = row.getString("title"),
        workspaceName = row.getString("workspaceName"),
        phase = when (row.getString("phase")) {
          "waiting_for_approval" -> Phase.WAITING_FOR_APPROVAL
          "waiting_for_input" -> Phase.WAITING_FOR_INPUT
          else -> Phase.RUNNING
        },
        startedAt = row.text("startedAt")?.let(::parseTime),
        steps = steps(row),
      )
    }

    private fun steps(row: JSONObject): Steps? {
      val total = row.optInt("stepsTotal")
      if (total <= 0) return null
      return Steps(row.optInt("stepsDone").coerceIn(0, total), total)
    }

    /** A string field; null if it is missing or null. */
    private fun JSONObject.text(key: String): String? =
      if (isNull(key)) null else getString(key)

    private val FRACTION = Regex("\\.(\\d+)")

    /** ISO 8601 with or without a fraction (java.time needs Android 8). */
    fun parseTime(value: String): Long? {
      val fraction = FRACTION.find(value)?.groupValues?.get(1).orEmpty()
      val format = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssXXX", Locale.ROOT)
      return try {
        val seconds = format.parse(value.replace(FRACTION, "")) ?: return null
        seconds.time + fraction.padEnd(3, '0').take(3).toInt()
      } catch (_: ParseException) {
        null
      }
    }
  }
}
