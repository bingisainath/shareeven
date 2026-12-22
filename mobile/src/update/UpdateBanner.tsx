// src/update/UpdateBanner.tsx
// Above the chat list when a newer version is on Google Play: "Update" starts Google Play's in-app
// update, which downloads while the app is used; then "Restart" installs it (src/update/appUpdate.ts).
import React from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { Download, RefreshCw, X } from 'lucide-react-native';
import { installUpdate, startUpdate, useAppUpdate } from './appUpdate';
import { colors, radius, space } from '../theme';

const UpdateBanner: React.FC = () => {
  const { stage, progress, dismissed, dismiss } = useAppUpdate();
  if (stage === 'none' || (dismissed && stage === 'available')) return null;

  const [text, action, onPress] = stage === 'downloaded'
    ? ['The new version is ready', 'Restart', installUpdate]
    : stage === 'downloading'
      ? [`Downloading the new version${progress > 0 ? ` · ${Math.floor(progress * 100)}%` : '…'}`, null, null]
      : ['A new version of ShareEven is available', 'Update', () => startUpdate(false)];
  const Icon = stage === 'downloaded' ? RefreshCw : Download;

  return (
    <View style={styles.banner}>
      <Icon size={18} color={colors.primary700} />
      <Text style={styles.text}>{text}</Text>
      {action && onPress && (
        <Pressable onPress={onPress} accessibilityRole="button" hitSlop={8}>
          <Text style={styles.action}>{action}</Text>
        </Pressable>
      )}
      {stage === 'available' && (
        <Pressable onPress={dismiss} accessibilityRole="button" accessibilityLabel="Not now" hitSlop={8}>
          <X size={16} color={colors.muted500} />
        </Pressable>
      )}
    </View>
  );
};

const styles = StyleSheet.create({
  banner: {
    flexDirection: 'row', alignItems: 'center', gap: space(2.5), marginHorizontal: space(4), marginBottom: space(2),
    paddingHorizontal: space(3.5), paddingVertical: space(2.5), borderRadius: radius.md, backgroundColor: colors.primary50,
  },
  text: { flex: 1, fontSize: 14, fontWeight: '500', color: colors.primary800 },
  action: { fontSize: 13, fontWeight: '700', color: colors.primary700, textDecorationLine: 'underline' },
});

export default UpdateBanner;
