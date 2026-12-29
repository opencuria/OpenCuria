package expo.modules.opencuriapush

import android.annotation.SuppressLint
import android.app.Notification
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationChannelCompat
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import expo.modules.opencuriapush.AgentNotificationRecord.Action

/**
 * The silent, ongoing notification that shows an account's agents at work:
 * Android's counterpart to the Live Activity. From Android 16 on it is a Live
 * Update, with a chip in the status bar.
 *
 * The app shows the server's state after each sync, [PushMessagingService]
 * the states pushed in between. There is one notification per account and
 * organization, so nothing ever shows twice.
 */
internal class AgentNotifications(context: Context) {
  private val context = context.applicationContext
  private val notifications = NotificationManagerCompat.from(this.context)
  private val store = this.context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)

  /** Whether the user lets the app show it. */
  val isAllowed: Boolean
    get() = notifications.areNotificationsEnabled() &&
      notifications.getNotificationChannelCompat(CHANNEL)?.importance !=
      NotificationManagerCompat.IMPORTANCE_NONE

  /** From now on, pushed states of this registration are shown. */
  fun enable(deviceId: String) = synchronized(LOCK) {
    if (record(deviceId) == null) save(deviceId, AgentNotificationRecord())
  }

  /** Takes the notification away; states still on their way show nothing. */
  fun disable(deviceId: String) = synchronized(LOCK) {
    store.edit().remove(updatedAtKey(deviceId)).remove(dismissedKey(deviceId)).commit()
    notifications.cancel(deviceId, ID)
  }

  /** Takes every notification of the app away, alerts too: the user signed out. */
  fun disableAll() = synchronized(LOCK) {
    store.edit().clear().commit()
    notifications.cancelAll()
  }

  fun show(state: AgentActivityState): Unit = synchronized(LOCK) {
    val record = record(state.deviceId) ?: return
    when (record.actionFor(state)) {
      Action.IGNORE -> return
      Action.CANCEL -> notifications.cancel(state.deviceId, ID)
      Action.SHOW -> if (!post(state)) return
    }
    save(state.deviceId, AgentNotificationRecord(state.updatedAt))
  }

  /** Remembers that the user swiped the notification away. */
  fun dismissed(deviceId: String): Unit = synchronized(LOCK) {
    val record = record(deviceId) ?: return
    save(deviceId, record.copy(dismissed = true))
  }

  private fun record(deviceId: String): AgentNotificationRecord? {
    if (!store.contains(updatedAtKey(deviceId))) return null
    return AgentNotificationRecord(
      store.getLong(updatedAtKey(deviceId), 0),
      store.getBoolean(dismissedKey(deviceId), false),
    )
  }

  private fun save(deviceId: String, record: AgentNotificationRecord) {
    store.edit()
      .putLong(updatedAtKey(deviceId), record.updatedAt)
      .putBoolean(dismissedKey(deviceId), record.dismissed)
      .commit()
  }

  /** Shows or replaces the notification; false for a state too old to show. */
  @SuppressLint("MissingPermission") // isAllowed covers it.
  private fun post(state: AgentActivityState): Boolean {
    val content = AgentNotificationContent.of(state) ?: return false
    val lifetime = state.staleAt?.let { it - System.currentTimeMillis() }
    if (!isAllowed || (lifetime != null && lifetime <= 0)) return false
    notifications.createNotificationChannel(
      NotificationChannelCompat.Builder(CHANNEL, NotificationManagerCompat.IMPORTANCE_LOW)
        .setName("Running agents")
        .setDescription("What your agents are working on, without sound")
        .setShowBadge(false)
        .build(),
    )
    notifications.notify(state.deviceId, ID, build(state, content, lifetime))
    return true
  }

  private fun build(
    state: AgentActivityState,
    content: AgentNotificationContent,
    lifetime: Long?,
  ): Notification {
    val builder = NotificationCompat.Builder(context, CHANNEL)
      .setSmallIcon(appMetaData(context).getInt(ICON, context.applicationInfo.icon))
      .setContentTitle(content.title)
      .setContentText(content.text)
      .setCategory(NotificationCompat.CATEGORY_PROGRESS)
      // Android 7 cannot let it time out, so there the user can swipe it away.
      .setOngoing(Build.VERSION.SDK_INT >= Build.VERSION_CODES.O)
      .setRequestPromotedOngoing(true)
      .setOnlyAlertOnce(true)
      .setContentIntent(open(content.link))
      .setDeleteIntent(dismissal(state))
    appMetaData(context).getInt(COLOR).takeIf { it != 0 }
      ?.let { builder.setColor(ContextCompat.getColor(context, it)) }
    content.callToAct?.let(builder::setShortCriticalText)
    val since = content.runningSince
    builder.setShowWhen(since != null).setUsesChronometer(since != null)
    // A phone whose clock is slow would count up to zero first.
    since?.let { builder.setWhen(minOf(it, System.currentTimeMillis())) }
    lifetime?.let(builder::setTimeoutAfter)
    return builder.setProgress(content).build()
  }

  /** The lead's steps, and the other runs below when it is expanded. */
  private fun NotificationCompat.Builder.setProgress(content: AgentNotificationContent) = apply {
    val steps = content.steps
    if (content.others.isEmpty() && steps != null && steps.total <= MAX_SEGMENTS) {
      setStyle(
        NotificationCompat.ProgressStyle()
          .setProgressSegments(
            List(steps.total) { NotificationCompat.ProgressStyle.Segment(1) },
          )
          .setProgress(steps.done),
      )
      return@apply
    }
    steps?.let { setProgress(it.total, it.done, false) }
    val lines = listOf(content.text) + content.others
    setStyle(NotificationCompat.BigTextStyle().bigText(lines.joinToString("\n")))
  }

  private fun open(link: String): PendingIntent = PendingIntent.getActivity(
    context,
    0,
    Intent(context, AgentLinkActivity::class.java)
      .setData(Uri.parse(link))
      .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
  )

  private fun dismissal(state: AgentActivityState): PendingIntent = PendingIntent.getBroadcast(
    context,
    0,
    Intent(context, AgentNotificationDismissal::class.java)
      // Distinguishes the accounts' intents.
      .setData(Uri.fromParts(DISMISSAL_SCHEME, state.deviceId, null))
      .putExtra(STALE_AT, state.staleAt ?: Long.MAX_VALUE),
    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
  )

  internal companion object {
    private val LOCK = Any()
    private const val PREFERENCES = "opencuria.push.activity"
    private const val CHANNEL = "running-agents"
    private const val ID = 1
    /** More steps are too narrow to tell apart. */
    private const val MAX_SEGMENTS = 12
    private const val ICON = "expo.modules.notifications.default_notification_icon"
    private const val COLOR = "expo.modules.notifications.default_notification_color"
    private const val DISMISSAL_SCHEME = "opencuria-dismissal"
    const val STALE_AT = "staleAt"

    private fun updatedAtKey(deviceId: String) = "$deviceId.updatedAt"
    private fun dismissedKey(deviceId: String) = "$deviceId.dismissed"
  }
}

/** Android tells that a notification is gone, also when it timed out. */
class AgentNotificationDismissal : BroadcastReceiver() {
  override fun onReceive(context: Context, intent: Intent) {
    val deviceId = intent.data?.schemeSpecificPart ?: return
    val staleAt = intent.getLongExtra(AgentNotifications.STALE_AT, 0)
    if (System.currentTimeMillis() < staleAt) AgentNotifications(context).dismissed(deviceId)
  }
}
