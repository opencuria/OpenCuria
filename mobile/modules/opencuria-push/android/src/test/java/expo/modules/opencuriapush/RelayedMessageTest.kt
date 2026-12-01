package expo.modules.opencuriapush

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RelayedMessageTest {
  private val receive = "com.google.android.c2dm.intent.RECEIVE"
  private val data = setOf("enc", "google.message_id", "google.sent_time", "from")

  @Test
  fun relaysTheProxysDataMessages() {
    assertTrue(isRelayedMessage(receive, null, data))
    assertTrue(isRelayedMessage(receive, "gcm", data))
    assertTrue(
      isRelayedMessage(
        "com.google.firebase.messaging.RECEIVE_DIRECT_BOOT",
        null,
        data,
      ),
    )
  }

  @Test
  fun dropsMessagesWithoutCiphertext() {
    assertFalse(
      isRelayedMessage(receive, null, setOf("title", "body", "from")),
    )
    assertFalse(isRelayedMessage(receive, "gcm", emptySet()))
  }

  @Test
  fun dropsNotificationMessagesTheSdkWouldShowItself() {
    val plaintext = setOf("gcm.n.e", "gcm.notification.title", "gcm.notification.body")
    assertFalse(isRelayedMessage(receive, null, plaintext))
    assertFalse(isRelayedMessage(receive, null, data + plaintext))
    assertFalse(isRelayedMessage(receive, null, data + "gcm.n.title"))
  }

  @Test
  fun passesEverythingThatIsNotAMessage() {
    assertTrue(
      isRelayedMessage(
        "com.google.firebase.messaging.NEW_TOKEN",
        null,
        setOf("token"),
      ),
    )
    assertTrue(isRelayedMessage(receive, "deleted_messages", emptySet()))
    assertTrue(isRelayedMessage(null, null, emptySet()))
  }
}
