package com.shareeven.app

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.os.Build
import com.facebook.react.PackageList
import com.facebook.react.ReactApplication
import com.facebook.react.ReactHost
import com.facebook.react.ReactNativeApplicationEntryPoint.loadReactNative
import com.facebook.react.defaults.DefaultReactHost.getDefaultReactHost

class MainApplication : Application(), ReactApplication {

  override val reactHost: ReactHost by lazy {
    getDefaultReactHost(
      context = applicationContext,
      packageList =
        PackageList(this).packages.apply {
          // Packages that cannot be autolinked yet can be added manually here, for example:
          // add(MyReactNativePackage())
          add(NotificationsPackage()) // clears read chats from the notification shade
          add(SharePackage()) // "Share to ShareEven" from other apps
          add(AppUpdatePackage()) // Google Play in-app updates
        },
    )
  }

  override fun onCreate() {
    super.onCreate()
    loadReactNative(this)
    createNotificationChannels()
  }

  /**
   * The server sends chat notifications to the "messages" channel (backend/app/services/push.py) and
   * reminders to update the app to "updates" (backend/app/services/app_release.py).
   */
  private fun createNotificationChannels() {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
    val messages = NotificationChannel("messages", "Messages", NotificationManager.IMPORTANCE_HIGH).apply {
      description = "New messages in your chats"
    }
    val updates = NotificationChannel("updates", "App updates", NotificationManager.IMPORTANCE_DEFAULT).apply {
      description = "When a new version of ShareEven is ready"
    }
    getSystemService(NotificationManager::class.java).createNotificationChannels(listOf(messages, updates))
  }
}
