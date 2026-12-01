package expo.modules.opencuriapush

private val RECEIVE_ACTIONS = setOf(
  "com.google.android.c2dm.intent.RECEIVE",
  "com.google.firebase.messaging.RECEIVE_DIRECT_BOOT",
)
private val NOTIFICATION_PREFIXES = listOf("gcm.n.", "gcm.notification.")

/**
 * Whether an intent FCM delivers to [PushMessagingService] may go on: anything
 * but a message (new tokens, deleted-message notices), or a data message with
 * the proxy's ciphertext (`enc`) and no notification block.
 */
internal fun isRelayedMessage(action: String?, messageType: String?, keys: Set<String>): Boolean {
  if (action !in RECEIVE_ACTIONS || (messageType != null && messageType != "gcm")) {
    return true
  }
  return "enc" in keys && keys.none { key -> NOTIFICATION_PREFIXES.any(key::startsWith) }
}
