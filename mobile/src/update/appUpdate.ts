// src/update/appUpdate.ts
// Keeping the app up to date (Android):
// - The server says which version is the latest on Google Play and which is the oldest it still
//   works with (GET /app/android, set by app admins; backend/app/services/app_release.py).
// - Older than the minimum: only the "Update required" screen shows (UpdateRequired.tsx).
// - Behind the latest: a banner on the chat list offers Google Play's in-app update, which
//   downloads while the app is used and then asks to restart (UpdateBanner.tsx).
// The in-app update itself is Google Play's (android/.../AppUpdateModule.kt); apps not installed
// from Google Play get the Play Store page instead.

import axios from 'axios';
import { AppState, NativeEventEmitter, NativeModules, Platform } from 'react-native';
import { create } from 'zustand';
import { API_V1_URL } from '../config';

type PlayCheck = { available: boolean; flexibleAllowed?: boolean; immediateAllowed?: boolean; status?: string };
type Native = {
  versionCode?: number;
  versionName?: string;
  check(): Promise<PlayCheck>;
  start(immediate: boolean): Promise<boolean>;
  complete(): void;
  openStore(): void;
};

const native: Native | undefined = Platform.OS === 'android' ? NativeModules.ShareEvenAppUpdate : undefined;

/** This app's versionCode (0 when unknown, e.g. on iPhone). Sent with the push token. */
export const appVersionCode = (): number => native?.versionCode ?? 0;
export const appVersionName = (): string => native?.versionName ?? '';

export type UpdateStage = 'none' | 'available' | 'downloading' | 'downloaded';

interface UpdateState {
  /** Older than the server's minimum: the app can't be used until it's updated. */
  required: boolean;
  stage: UpdateStage;
  progress: number; // 0..1 while downloading
  dismissed: boolean; // the banner was closed (until the next start)
  dismiss: () => void;
}

export const useAppUpdate = create<UpdateState>((set) => ({
  required: false,
  stage: 'none',
  progress: 0,
  dismissed: false,
  dismiss: () => set({ dismissed: true }),
}));

const CHECK_EVERY_MS = 6 * 60 * 60 * 1000;
let lastCheck = 0;
let play: PlayCheck = { available: false };

/** Ask the server and Google Play; called at start and when the app comes back (at most every few hours). */
export async function checkForUpdate(force = false): Promise<void> {
  if (!native || (!force && Date.now() - lastCheck < CHECK_EVERY_MS)) return;
  lastCheck = Date.now();
  const current = appVersionCode();
  const [policy, playCheck] = await Promise.all([
    axios.get(`${API_V1_URL}/app/android`, { timeout: 15000 }).then((r) => r.data?.data).catch(() => null),
    native.check().catch(() => ({ available: false } as PlayCheck)),
  ]);
  play = playCheck;
  const required = !!policy && current > 0 && current < (policy.min_version_code || 0);
  const behind = (!!policy && current > 0 && current < (policy.latest_version_code || 0)) || play.available;
  const { stage } = useAppUpdate.getState();
  const next: UpdateStage = play.status === 'downloaded' ? 'downloaded'
    : play.status === 'downloading' || play.status === 'pending' ? 'downloading'
      : stage === 'downloading' || stage === 'downloaded' ? stage
        : behind ? 'available' : 'none';
  useAppUpdate.setState({ required, stage: next });
}

/**
 * The person tapped Update. Google Play's flow when possible (flexible downloads in the background,
 * immediate is full screen); otherwise the Play Store page.
 */
export async function startUpdate(immediate = false): Promise<void> {
  if (!native) return;
  const allowed = immediate ? play.immediateAllowed : play.flexibleAllowed;
  if (!play.available || !allowed) {
    native.openStore();
    return;
  }
  try {
    const accepted = await native.start(immediate);
    if (accepted && !immediate) useAppUpdate.setState({ stage: 'downloading', progress: 0 });
  } catch {
    native.openStore();
  }
}

/** The download finished: install it (Google Play restarts the app). */
export const installUpdate = () => native?.complete();

export const openStore = () => native?.openStore();

/** Call once at startup (App.tsx). Returns a function that stops listening. */
export function watchForUpdates(): () => void {
  if (!native) return () => undefined;
  checkForUpdate(true).catch(() => undefined);
  const appState = AppState.addEventListener('change', (state) => {
    if (state === 'active') checkForUpdate().catch(() => undefined);
  });
  const events = new NativeEventEmitter(NativeModules.ShareEvenAppUpdate).addListener(
    'ShareEvenUpdateStatus',
    (e: { status: string; bytesDownloaded: number; totalBytes: number }) => {
      if (e.status === 'downloading' || e.status === 'pending') {
        useAppUpdate.setState({ stage: 'downloading', progress: e.totalBytes > 0 ? e.bytesDownloaded / e.totalBytes : 0, dismissed: false });
      } else if (e.status === 'downloaded') {
        useAppUpdate.setState({ stage: 'downloaded', progress: 1, dismissed: false });
      } else if (e.status === 'failed' || e.status === 'canceled') {
        useAppUpdate.setState({ stage: 'available', progress: 0 });
      }
    },
  );
  return () => {
    appState.remove();
    events.remove();
  };
}
