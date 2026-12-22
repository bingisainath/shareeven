// src/update/UpdateRequired.tsx
// Covers the whole app when this version is older than the server's minimum (src/update/appUpdate.ts):
// the server no longer works with it, so the only way forward is updating.
import React from 'react';
import { Modal, StyleSheet, Text, View } from 'react-native';
import { Download } from 'lucide-react-native';
import { Button } from '../components/common/ui';
import { appVersionName, startUpdate, useAppUpdate } from './appUpdate';
import { colors, space } from '../theme';

const UpdateRequired: React.FC = () => {
  const required = useAppUpdate((s) => s.required);
  if (!required) return null;
  return (
    <Modal visible animationType="fade" statusBarTranslucent onRequestClose={() => undefined}>
      <View style={styles.page}>
        <View style={styles.icon}><Download size={32} color={colors.primary700} /></View>
        <Text style={styles.title}>Update ShareEven</Text>
        <Text style={styles.text}>
          This version{appVersionName() ? ` (${appVersionName()})` : ''} is no longer supported. Update from Google Play to keep
          using ShareEven. Your chats and expenses stay on this phone.
        </Text>
        <Button title="Update now" icon={Download} onPress={() => startUpdate(true)} style={styles.button} />
      </View>
    </Modal>
  );
};

const styles = StyleSheet.create({
  page: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: space(8), backgroundColor: colors.background },
  icon: { width: 72, height: 72, borderRadius: 36, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.primary50 },
  title: { marginTop: space(5), fontSize: 22, fontWeight: '700', color: colors.muted900 },
  text: { marginTop: space(3), fontSize: 15, lineHeight: 22, textAlign: 'center', color: colors.muted600 },
  button: { marginTop: space(6), alignSelf: 'stretch' },
});

export default UpdateRequired;
