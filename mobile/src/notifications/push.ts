// src/notifications/push.ts
// Push notifications through Firebase Cloud Messaging.
// The server sends them when a message arrives (backend/app/services/push.py); here we ask
// permission, register this phone's token, and open the right chat when one is tapped.
// Until the Firebase config file is added (android/app/google-services.json,
// ios/GoogleService-Info.plist) there's no Firebase app and all of this quietly does nothing.

import { NativeEventEmitter, NativeModules, PermissionsAndroid, Platform } from 'react-native';
import { getApps } from '@react-native-firebase/app';
import {
  AuthorizationStatus,
  getInitialNotification,
  getMessaging,
  getToken,
  hasPermission,
  onMessage,
  onNotificationOpenedApp,
  onTokenRefresh,
  requestPermission,
  setBackgroundMessageHandler,
} from '@react-native-firebase/messaging';
import type { RemoteMessage } from '@react-native-firebase/messaging';
import { api } from '../api/client';
import { appVersionCode, openStore } from '../update/appUpdate';

let currentToken: string | null = null;
let stopTokenRefresh: (() => void) | null = null;

const configured = () => getApps().length > 0;

/** Whether notifications are allowed; `ask` shows the phone's permission prompt if needed. */
async function allowed(ask: boolean): Promise<boolean> {
  if (Platform.OS === 'android') {
    if (Number(Platform.Version) < 33) return true; // no runtime permission before Android 13
    if (!ask) return PermissionsAndroid.check(PermissionsAndroid.PERMISSIONS.POST_NOTIFICATIONS);
    const result = await PermissionsAndroid.request(PermissionsAndroid.PERMISSIONS.POST_NOTIFICATIONS);
    return result === PermissionsAndroid.RESULTS.GRANTED;
  }
  const status = await (ask ? requestPermission : hasPermission)(getMessaging());
  return status === AuthorizationStatus.AUTHORIZED || status === AuthorizationStatus.PROVISIONAL;
}

// Android only (android/app/.../NotificationsModule.kt); elsewhere these do nothing
const shade: { clear(ids: string[]): void; clearAll(): void; showMessage?: unknown; initialChat?(): Promise<string | null> } | undefined =
  NativeModules.ShareEvenNotifications;

async function register(token: string) {
  currentToken = token;
  await api.post('/devices', {
    token,
    platform: Platform.OS === 'ios' ? 'ios' : 'android',
    // This app decrypts chat messages and shows their notifications itself (src/notifications/messageNotification.ts)
    renders_messages: Platform.OS === 'android' && !!shade?.showMessage,
    // For update reminders (backend/app/services/app_release.py)
    ...(appVersionCode() ? { app_version: appVersionCode() } : {}),
  });
}

/**
 * Call once at startup (index.js, with showMessageNotification): chat pushes that arrive while the app is in the background or
 * closed are decrypted and shown by the app (they carry no notification of their own).
 */
export function handlePushesInBackground(show: (data: NonNullable<RemoteMessage['data']>) => Promise<void>): void {
  if (!configured()) return;
  setBackgroundMessageHandler(getMessaging(), async (message) => {
    if (message.data?.type === 'message') await show(message.data);
  });
}

/**
 * While the app is open, Firebase hands pushes to the app instead of the background handler, so
 * nothing showed. Chat pushes are shown the same way here, except for the chat being looked at
 * (`viewing(conversationId)`). Returns a function that stops listening.
 */
export function handlePushesInForeground(
  show: (data: NonNullable<RemoteMessage['data']>) => Promise<void>,
  viewing: (conversationId: string) => boolean,
): () => void {
  if (!configured()) return () => undefined;
  return onMessage(getMessaging(), async (message) => {
    const data = message.data;
    if (data?.type !== 'message' || typeof data.conversationId !== 'string') return;
    if (viewing(data.conversationId)) return;
    await show(data).catch(() => undefined);
  });
}

/**
 * Register this phone for notifications. After sign-in it asks permission (`ask`); on each
 * reconnect it registers again without asking, because a start while the server was unreachable
 * skipped it and a reinstall gives the phone a new token. Safe to call more than once.
 */
export async function enablePush(options: { ask?: boolean } = {}): Promise<void> {
  if (!configured()) return;
  try {
    if (!(await allowed(options.ask !== false))) return;
    const messaging = getMessaging();
    await register(await getToken(messaging));
    stopTokenRefresh?.();
    stopTokenRefresh = onTokenRefresh(messaging, (token) => {
      register(token).catch(() => undefined);
    });
  } catch {
    // No network or Play Services: try again next sign-in / app start
  }
}

/**
 * For Settings: 'unavailable' when this build has no Firebase config, otherwise whether the phone
 * allows ShareEven notifications ('off' = turned off in the phone's settings or never allowed).
 */
export async function pushStatus(): Promise<'unavailable' | 'on' | 'off'> {
  if (!configured()) return 'unavailable';
  try {
    if (Platform.OS === 'android') {
      if (Number(Platform.Version) < 33) return 'on';
      return (await PermissionsAndroid.check(PermissionsAndroid.PERMISSIONS.POST_NOTIFICATIONS)) ? 'on' : 'off';
    }
    const status = await hasPermission(getMessaging());
    return status === AuthorizationStatus.AUTHORIZED || status === AuthorizationStatus.PROVISIONAL ? 'on' : 'off';
  } catch {
    return 'off';
  }
}

/** Before logout: stop notifications to this phone for the account that's leaving. */
export async function disablePush(): Promise<void> {
  stopTokenRefresh?.();
  stopTokenRefresh = null;
  if (!currentToken) return;
  try {
    await api.post('/devices/remove', { token: currentToken });
  } catch {
    // the server forgets tokens Firebase reports as gone
  }
  currentToken = null;
}

/**
 * When a notification is tapped (app in background or closed): `open(conversationId)` for a
 * message, `openNotices()` for a notice from the ShareEven team.
 */
export function onNotificationTap(open: (conversationId: string) => void, openNotices?: () => void): () => void {
  // Chat notifications the app showed itself
  const openChat = (id: string | null) => { if (id) open(id); };
  shade?.initialChat?.().then(openChat).catch(() => undefined);
  const taps = shade?.initialChat ? new NativeEventEmitter(NativeModules.ShareEvenNotifications).addListener('ShareEvenOpenChat', openChat) : null;
  if (!configured()) return () => taps?.remove();
  const messaging = getMessaging();
  const handle = (message: RemoteMessage | null) => {
    if (message?.data?.type === 'notice') {
      openNotices?.();
      return;
    }
    if (message?.data?.type === 'app_update') {
      openStore();
      return;
    }
    const conversationId = message?.data?.conversationId;
    if (typeof conversationId === 'string' && conversationId) open(conversationId);
  };
  getInitialNotification(messaging).then(handle).catch(() => undefined);
  const stop = onNotificationOpenedApp(messaging, handle);
  return () => {
    stop();
    taps?.remove();
  };
}

/** Take these chats' notifications off the phone once they're read (here or on another device). */
export function clearChatNotifications(conversationIds: string[]): void {
  if (conversationIds.length) shade?.clear(conversationIds);
}

/** Signing out: nothing of this account stays in the notification shade. */
export function clearAllNotifications(): void {
  shade?.clearAll();
}
