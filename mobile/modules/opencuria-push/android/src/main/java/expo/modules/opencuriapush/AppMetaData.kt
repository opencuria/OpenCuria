package expo.modules.opencuriapush

import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle

/** The app's manifest meta-data: what the expo-notifications plugin set. */
internal fun appMetaData(context: Context): Bundle {
  val info = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
    context.packageManager.getApplicationInfo(
      context.packageName,
      PackageManager.ApplicationInfoFlags.of(PackageManager.GET_META_DATA.toLong()),
    )
  } else {
    @Suppress("DEPRECATION")
    context.packageManager.getApplicationInfo(context.packageName, PackageManager.GET_META_DATA)
  }
  return info.metaData ?: Bundle.EMPTY
}
