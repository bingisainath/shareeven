# Add project specific ProGuard rules here.
# By default, the flags in this file are appended to flags specified
# in /usr/local/Cellar/android-sdk/24.3.3/tools/proguard/proguard-android.txt
# You can edit the include path and order by changing the proguardFiles
# directive in build.gradle.
#
# For more details, see
#   http://developer.android.com/guide/developing/tools/proguard.html

# Add any project specific keep options here:

# ---- R8 for release builds (shrinks and obfuscates; the mapping file ships inside the .aab, so Google
# Play shows readable crash stack traces). Keep line numbers for those traces.
-keepattributes SourceFile,LineNumberTable
-renamesourcefileattribute SourceFile

# React Native's C++ side registers and looks up its Java classes by name at startup (JNI); its own
# rules don't cover them all (R8 removed com.facebook.react.devsupport.CxxInspectorPackagerConnection
# and the app crashed on launch).
-keep class com.facebook.react.** { *; }
-keep class com.facebook.jni.** { *; }
-keep class com.facebook.hermes.** { *; }
-keep class com.facebook.soloader.** { *; }
-keep class com.facebook.yoga.** { *; }
-keep class com.facebook.fbreact.** { *; }
-keep class com.facebook.common.** { *; }
-keep class com.facebook.proguard.annotations.** { *; }

# Native (C++/JSI) libraries look these classes and methods up by name from native code, and most of
# them ship no keep rules of their own: R8 must not rename or remove them.
-keep class com.op.sqlite.** { *; }
-keep class com.margelo.nitro.** { *; }
-keep class org.linusu.** { *; }
-keep class com.oblador.keychain.** { *; }
-keep class com.rncamerakit.** { *; }
-keep class com.brentvatne.** { *; }
-keep class com.ReactNativeBlobUtil.** { *; }
-keep class com.reactlibrary.createthumbnail.** { *; }
-keep class com.reactnativeimageresizer.** { *; }
-keep class com.imagepicker.** { *; }
-keep class com.reactnativedocumentpicker.** { *; }
-keep class com.swmansion.rnscreens.** { *; }
-keep class com.reactnativepagerview.** { *; }
-keep class com.th3rdwave.safeareacontext.** { *; }
-keep class com.reactnativecommunity.clipboard.** { *; }
-keep class io.invertase.firebase.** { *; }

# The app's own native modules (notifications, sharing, pasting, in-app updates)
-keep class com.shareeven.app.** { *; }

# Classes these libraries reference but that aren't in the app (optional parts): don't fail the build
-dontwarn com.google.ads.interactivemedia.**
-dontwarn javax.annotation.**
