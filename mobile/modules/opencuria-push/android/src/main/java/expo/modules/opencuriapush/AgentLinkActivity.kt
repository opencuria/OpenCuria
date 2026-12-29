package expo.modules.opencuriapush

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import com.facebook.react.ReactApplication
import com.facebook.react.modules.core.DeviceEventManagerModule
import expo.modules.linking.ExpoLinkingModule

/**
 * Opens the app at the chat of a tapped notification.
 *
 * It hands the link to JavaScript itself instead of starting the app with it:
 * Android keeps the intent an activity was started with, and would open that
 * chat again whenever it recreates the app from the recent apps.
 */
class AgentLinkActivity : Activity() {
  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    val running = (application as? ReactApplication)?.reactHost?.currentReactContext
    intent.data?.let { link ->
      // Read when the app's screens start (`Linking.getLinkingURL`) ...
      ExpoLinkingModule.initialURL = link
      // ... and heard by those already there (`Linking.addEventListener`).
      running?.getNativeModule(DeviceEventManagerModule::class.java)?.emitNewIntentReceived(link)
    }
    packageManager.getLaunchIntentForPackage(packageName)?.let { launch ->
      // Android recreates an activity it has destroyed with the link it was
      // started with, for example a widget's: start a new one instead.
      if (running?.hasCurrentActivity() != true) {
        launch.addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK)
      }
      startActivity(launch)
    }
    finish()
  }
}
