// src/components/chat/ReadTicks.tsx
// "Read" receipt: blue ticks on a white disc. Plain light-blue ticks on the purple bubble looked
// almost the same as the white "delivered" ones.
import React from 'react';
import { StyleSheet, View } from 'react-native';
import { CheckCheck } from 'lucide-react-native';

export const READ_BLUE = '#1d8cf0';

const ReadTicks: React.FC = () => (
  <View style={styles.disc} accessibilityLabel="Read">
    <CheckCheck size={11} color={READ_BLUE} strokeWidth={3} />
  </View>
);

const styles = StyleSheet.create({
  disc: { width: 16, height: 16, borderRadius: 8, backgroundColor: '#fff', alignItems: 'center', justifyContent: 'center' },
});

export default ReadTicks;
