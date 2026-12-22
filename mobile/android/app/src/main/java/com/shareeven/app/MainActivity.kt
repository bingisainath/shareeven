package com.shareeven.app

import android.content.Intent
import android.os.Bundle
import com.facebook.react.ReactActivity
import com.facebook.react.ReactActivityDelegate
import com.facebook.react.defaults.DefaultNewArchitectureEntryPoint.fabricEnabled
import com.facebook.react.defaults.DefaultReactActivityDelegate
import com.swmansion.rnscreens.fragment.restoration.RNScreensFragmentFactory

class MainActivity : ReactActivity() {

  /**
   * Returns the name of the main component registered from JavaScript. This is used to schedule
   * rendering of the component.
   */
  override fun getMainComponentName(): String = "Papyris"

  /**
   * Android closed the app in the background and is reopening it (from recents or a notification).
   * Without this factory react-native-screens refuses the saved screens and the app crashes on start;
   * with it they're dropped and React Navigation builds the screens again.
   */
  override fun onCreate(savedInstanceState: Bundle?) {
    supportFragmentManager.fragmentFactory = RNScreensFragmentFactory()
    super.onCreate(savedInstanceState)
  }

  /**
   * Returns the instance of the [ReactActivityDelegate]. We use [DefaultReactActivityDelegate]
   * which allows you to enable New Architecture with a single boolean flags [fabricEnabled]
   */
  override fun createReactActivityDelegate(): ReactActivityDelegate =
      DefaultReactActivityDelegate(this, mainComponentName, fabricEnabled)

  /**
   * Back on the first screen (React Navigation has nowhere to go back to).
   *
   * React Native 0.82 handles this by switching off its back callback and never switching it on again,
   * so after leaving the app once, every later back skipped React Navigation and closed the app (even
   * inside a chat). Going to the background like Android's home screen keeps the callback, and the app
   * opens again where it was.
   */
  override fun invokeDefaultOnBackPressed() {
    moveTaskToBack(true)
  }

  /** A chat notification tapped, or something shared to the app, while it was open in the background. */
  override fun onNewIntent(intent: Intent) {
    super.onNewIntent(intent)
    setIntent(intent)
    NotificationsModule.onNewIntent(intent)
    ShareModule.onNewIntent(intent)
  }
}
