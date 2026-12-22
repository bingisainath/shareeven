package com.shareeven.app

import android.content.Intent
import android.net.Uri
import androidx.activity.ComponentActivity
import androidx.activity.result.ActivityResultLauncher
import androidx.activity.result.IntentSenderRequest
import androidx.activity.result.contract.ActivityResultContracts
import com.facebook.react.ReactPackage
import com.facebook.react.bridge.Arguments
import com.facebook.react.bridge.NativeModule
import com.facebook.react.bridge.Promise
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.bridge.ReactContextBaseJavaModule
import com.facebook.react.bridge.ReactMethod
import com.facebook.react.bridge.UiThreadUtil
import com.facebook.react.uimanager.ViewManager
import com.google.android.play.core.appupdate.AppUpdateManagerFactory
import com.google.android.play.core.appupdate.AppUpdateOptions
import com.google.android.play.core.install.InstallStateUpdatedListener
import com.google.android.play.core.install.model.AppUpdateType
import com.google.android.play.core.install.model.InstallStatus
import com.google.android.play.core.install.model.UpdateAvailability

/**
 * Google Play in-app updates (src/update/appUpdate.ts):
 * - check(): is a newer version on Google Play, and may it be installed in the background
 *   (flexible) or only full screen (immediate)
 * - start(immediate): Google Play's own update screen. Flexible downloads while the app is used and
 *   reports progress as "ShareEvenUpdateStatus" events; complete() then installs and restarts.
 * Only works for apps installed from Google Play; elsewhere check() says no update.
 * The app's own version is in the constants (versionCode, versionName).
 */
class AppUpdateModule(context: ReactApplicationContext) : ReactContextBaseJavaModule(context) {
  override fun getName() = "ShareEvenAppUpdate"

  private val manager by lazy { AppUpdateManagerFactory.create(reactApplicationContext) }
  private var launcher: ActivityResultLauncher<IntentSenderRequest>? = null
  private var launcherActivity: ComponentActivity? = null
  private var pending: Promise? = null

  private val progress = InstallStateUpdatedListener { state ->
    reactApplicationContext.emitDeviceEvent(EVENT_STATUS, Arguments.createMap().apply {
      putString("status", statusName(state.installStatus()))
      putDouble("bytesDownloaded", state.bytesDownloaded().toDouble())
      putDouble("totalBytes", state.totalBytesToDownload().toDouble())
    })
  }

  override fun getConstants(): Map<String, Any> {
    val info = reactApplicationContext.packageManager.getPackageInfo(reactApplicationContext.packageName, 0)
    @Suppress("DEPRECATION")
    val code = if (android.os.Build.VERSION.SDK_INT >= 28) info.longVersionCode.toInt() else info.versionCode
    return mapOf("versionCode" to code, "versionName" to (info.versionName ?: ""))
  }

  @ReactMethod
  fun check(promise: Promise) {
    manager.appUpdateInfo
      .addOnSuccessListener { info ->
        val available = info.updateAvailability() == UpdateAvailability.UPDATE_AVAILABLE ||
          info.updateAvailability() == UpdateAvailability.DEVELOPER_TRIGGERED_UPDATE_IN_PROGRESS
        promise.resolve(Arguments.createMap().apply {
          putBoolean("available", available)
          putInt("availableVersionCode", if (available) info.availableVersionCode() else 0)
          putBoolean("flexibleAllowed", info.isUpdateTypeAllowed(AppUpdateType.FLEXIBLE))
          putBoolean("immediateAllowed", info.isUpdateTypeAllowed(AppUpdateType.IMMEDIATE))
          putInt("staleDays", info.clientVersionStalenessDays() ?: -1)
          putString("status", statusName(info.installStatus()))
        })
      }
      // Not installed from Google Play, no Play Store, or offline: there's just no update to offer
      .addOnFailureListener { promise.resolve(Arguments.createMap().apply { putBoolean("available", false); putString("error", it.message) }) }
  }

  /** Resolves true if the person accepted (flexible: the download started), false if they declined. */
  @ReactMethod
  fun start(immediate: Boolean, promise: Promise) {
    val activity = reactApplicationContext.currentActivity as? ComponentActivity
      ?: return promise.reject("no_activity", "The app isn't on screen")
    manager.appUpdateInfo
      .addOnSuccessListener { info ->
        val type = if (immediate) AppUpdateType.IMMEDIATE else AppUpdateType.FLEXIBLE
        if (!info.isUpdateTypeAllowed(type)) return@addOnSuccessListener promise.resolve(false)
        UiThreadUtil.runOnUiThread {
          try {
            if (!immediate) manager.registerListener(progress)
            pending?.resolve(false)
            pending = promise
            manager.startUpdateFlowForResult(info, launcherFor(activity), AppUpdateOptions.newBuilder(type).build())
          } catch (e: Exception) {
            pending = null
            promise.reject("update_failed", e.message, e)
          }
        }
      }
      .addOnFailureListener { promise.reject("update_failed", it.message, it) }
  }

  /** A flexible update finished downloading: install it (the app restarts). */
  @ReactMethod
  fun complete() {
    manager.completeUpdate()
  }

  /** The Play Store page, for when an in-app update isn't possible. */
  @ReactMethod
  fun openStore() {
    val activity = reactApplicationContext.currentActivity ?: return
    val market = Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=${reactApplicationContext.packageName}"))
    try {
      activity.startActivity(market)
    } catch (e: Exception) {
      activity.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://play.google.com/store/apps/details?id=${reactApplicationContext.packageName}")))
    }
  }

  // Registered on demand (an activity can register results at any time through its registry)
  private fun launcherFor(activity: ComponentActivity): ActivityResultLauncher<IntentSenderRequest> {
    if (launcherActivity !== activity || launcher == null) {
      launcher?.unregister()
      launcher = activity.activityResultRegistry.register("shareeven-app-update", ActivityResultContracts.StartIntentSenderForResult()) { result ->
        pending?.resolve(result.resultCode == android.app.Activity.RESULT_OK)
        pending = null
      }
      launcherActivity = activity
    }
    return launcher!!
  }

  private fun statusName(status: Int) = when (status) {
    InstallStatus.PENDING -> "pending"
    InstallStatus.DOWNLOADING -> "downloading"
    InstallStatus.DOWNLOADED -> "downloaded"
    InstallStatus.INSTALLING -> "installing"
    InstallStatus.INSTALLED -> "installed"
    InstallStatus.FAILED -> "failed"
    InstallStatus.CANCELED -> "canceled"
    else -> "unknown"
  }

  override fun invalidate() {
    try { manager.unregisterListener(progress) } catch (e: Exception) {}
    launcher?.unregister()
    super.invalidate()
  }

  // For NativeEventEmitter
  @ReactMethod fun addListener(eventName: String) {}
  @ReactMethod fun removeListeners(count: Int) {}

  companion object {
    const val EVENT_STATUS = "ShareEvenUpdateStatus"
  }
}

class AppUpdatePackage : ReactPackage {
  override fun createNativeModules(context: ReactApplicationContext): List<NativeModule> = listOf(AppUpdateModule(context))
  override fun createViewManagers(context: ReactApplicationContext): List<ViewManager<*, *>> = emptyList()
}
