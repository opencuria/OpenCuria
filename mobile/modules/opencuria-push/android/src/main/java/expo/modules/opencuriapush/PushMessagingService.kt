package expo.modules.opencuriapush

import android.content.Intent
import android.util.Base64
import android.util.Log
import androidx.core.app.NotificationChannelCompat
import androidx.core.app.NotificationManagerCompat
import com.google.firebase.messaging.RemoteMessage
import expo.modules.notifications.notifications.enums.NotificationPriority
import expo.modules.notifications.notifications.model.Notification
import expo.modules.notifications.notifications.model.NotificationContent
import expo.modules.notifications.notifications.model.NotificationRequest
import expo.modules.notifications.notifications.model.triggers.FirebaseNotificationTrigger
import expo.modules.notifications.service.ExpoFirebaseMessagingService
import expo.modules.notifications.service.NotificationsService
import expo.modules.notifications.service.delegates.ExpoHandlingDelegate
import org.json.JSONObject
import java.util.Date
import java.util.UUID

/**
 * Decrypts the push proxy's data messages. The state of running agents goes
 * to [AgentNotifications]; for an alert, expo-notifications gets a normal
 * notification, so presentation and tap handling stay unchanged.
 * A message none of the keys decrypts was meant for an account that signed out
 * and is dropped; only if a key itself cannot be read, a placeholder shows.
 * Messages without ciphertext or with a notification block are dropped as
 * well: the proxy never sends them, and showing them would let whoever holds
 * the FCM credentials write notifications.
 */
class PushMessagingService : ExpoFirebaseMessagingService() {
  /**
   * The FCM SDK itself shows a message with a notification block while the
   * app is in the background, without calling [onMessageReceived]; such
   * messages must not get that far.
   */
  override fun handleIntent(intent: Intent) {
    val extras = intent.extras
    val relayed = isRelayedMessage(
      intent.action,
      extras?.getString(MESSAGE_TYPE),
      extras?.keySet().orEmpty(),
    )
    if (!relayed) {
      Log.w(TAG, "Dropped a push message the push proxy did not send")
      return
    }
    super.handleIntent(intent)
  }

  override fun onMessageReceived(remoteMessage: RemoteMessage) {
    val encrypted = remoteMessage.data["enc"] ?: return
    val message = decrypt(encrypted)
    if (message == null && PushKeyStore(this).isReadable) return
    if (message?.optString("type") == ACTIVITY_TYPE) {
      val state = message.optJSONObject("state")?.let(AgentActivityState::decode)
      if (state != null) AgentNotifications(this).show(state)
      return
    }
    showAlert(remoteMessage, message)
  }

  private fun showAlert(remoteMessage: RemoteMessage, alert: JSONObject?) {
    val content = NotificationContent.Builder()
      .setTitle(alert?.optString("title")?.takeIf { it.isNotEmpty() } ?: FALLBACK_TITLE)
      .setText(alert?.optString("body")?.takeIf { it.isNotEmpty() } ?: FALLBACK_BODY)
      .setBody(alert?.optJSONObject("data") ?: JSONObject())
      .setPriority(NotificationPriority.HIGH)
      .useDefaultSound()
      .setAutoDismiss(true)
      .build()
    // The trigger carries only the channel, never the ciphertext, into JavaScript.
    val trigger = FirebaseNotificationTrigger(
      RemoteMessage.Builder("$packageName@push.opencuria")
        .setMessageId(remoteMessage.messageId ?: UUID.randomUUID().toString())
        .setData(alertChannel()?.let { mapOf("channelId" to it) } ?: emptyMap())
        .build(),
    )
    val identifier = alert?.optString("tag")?.takeIf { it.isNotEmpty() }
      ?: remoteMessage.messageId
      ?: UUID.randomUUID().toString()
    val sent = remoteMessage.sentTime.takeIf { it > 0 } ?: System.currentTimeMillis()
    NotificationsService.receive(
      this,
      Notification(NotificationRequest(identifier, content, trigger), Date(sent)),
    )
  }

  private val isAppOpen: Boolean
    get() = ExpoHandlingDelegate(this).isAppInForeground()

  /**
   * Who looks at the app gets a banner without sound or vibration. Android
   * decides that by channel, and shows no banner for a silenced notification.
   */
  private fun alertChannel(): String? {
    val channel = appMetaData(this).getString(DEFAULT_CHANNEL) ?: return null
    val notifications = NotificationManagerCompat.from(this)
    val importance = notifications.getNotificationChannelCompat(channel)?.importance
    if (!isAppOpen || importance != NotificationManagerCompat.IMPORTANCE_HIGH) return channel
    notifications.createNotificationChannel(
      NotificationChannelCompat.Builder(OPEN_CHANNEL, NotificationManagerCompat.IMPORTANCE_HIGH)
        .setName("Agent activity while the app is open")
        .setDescription("The same without sound and vibration")
        .setSound(null, null)
        .setVibrationEnabled(false)
        .build(),
    )
    return OPEN_CHANNEL
  }

  private fun decrypt(encrypted: String): JSONObject? {
    val body = try {
      Base64.decode(encrypted, Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP)
    } catch (_: IllegalArgumentException) {
      return null
    }
    val plaintext = PushKeyStore(this).all().firstNotNullOfOrNull { entry ->
      WebPushDecryptor.decrypt(body, entry.privateKey, entry.publicKey, entry.authSecret)
    }
    if (plaintext == null) {
      // For example after sign-out, which deletes the account's keys.
      Log.w(TAG, "No key on this device decrypts the push message")
      return null
    }
    return try {
      JSONObject(String(plaintext, Charsets.UTF_8))
    } catch (_: org.json.JSONException) {
      null
    }
  }

  private companion object {
    const val TAG = "OpenCuriaPush"
    const val FALLBACK_TITLE = "OpenCuria"
    const val FALLBACK_BODY = "New agent activity"
    const val MESSAGE_TYPE = "message_type"
    /** Marks agent state among the server's messages; alerts have no type. */
    const val ACTIVITY_TYPE = "opencuria.live-activity"
    const val OPEN_CHANNEL = "agent-activity-open"
    /** The channel the expo-notifications plugin set as Firebase's default. */
    const val DEFAULT_CHANNEL = "com.google.firebase.messaging.default_notification_channel_id"
  }
}
