package expo.modules.opencuriapush

import android.util.Base64
import expo.modules.kotlin.exception.CodedException
import expo.modules.kotlin.exception.Exceptions
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition
import expo.modules.kotlin.records.Field
import expo.modules.kotlin.records.Record
import org.json.JSONException
import org.json.JSONObject
import java.util.UUID

/**
 * Creates and deletes this installation's push decryption keys. JavaScript
 * only ever receives the public half, which it registers with the server. It
 * also hands over the server's states for the ongoing notification
 * ([AgentNotifications]).
 */
class OpenCuriaPushModule : Module() {
  override fun definition() = ModuleDefinition {
    Name("OpenCuriaPush")

    AsyncFunction("getKeys") { id: String ->
      val entry = store().getOrCreate(accountId(id))
      mapOf("publicKey" to base64url(entry.publicKey), "authSecret" to base64url(entry.authSecret))
    }

    AsyncFunction("deleteKeys") { id: String ->
      store().delete(accountId(id))
    }

    // Signed out, which works without the server: nothing of the account stays
    // on screen, and what its server still sends is dropped.
    AsyncFunction("forgetAccounts") { ->
      store().deleteAll()
      notifications().disableAll()
    }

    AsyncFunction("configureActivity") { destination: ActivityDestinationRecord ->
      notifications().enable(accountId(destination.deviceId))
    }

    AsyncFunction("showActivity") { snapshot: String ->
      val state = try {
        AgentActivityState.decode(JSONObject(snapshot))
      } catch (_: JSONException) {
        null
      }
      state?.let { notifications().show(it) }
    }

    AsyncFunction("stopActivity") { id: String ->
      notifications().disable(accountId(id))
    }

    AsyncFunction("isActivityAllowed") { -> notifications().isAllowed }
  }

  private fun context() = appContext.reactContext ?: throw Exceptions.ReactContextLost()

  private fun store() = PushKeyStore(context())

  private fun notifications() = AgentNotifications(context())

  private fun accountId(id: String): String = try {
    UUID.fromString(id).toString()
  } catch (_: IllegalArgumentException) {
    throw CodedException("ERR_INVALID_ID", "Push keys are stored per installation ID (a UUID).", null)
  }

  private fun base64url(bytes: ByteArray): String =
    Base64.encodeToString(bytes, Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP)
}

/** The part of `ActivityDestination` (liveActivity.types.ts) Android needs. */
internal class ActivityDestinationRecord : Record {
  @Field
  val deviceId: String = ""
}
