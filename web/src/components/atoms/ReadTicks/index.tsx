// src/components/atoms/ReadTicks/index.tsx
// "Read" receipt: blue ticks on a white disc. Plain light-blue ticks on the purple bubble looked
// almost the same as the white "delivered" ones.
import React from 'react';
import Icon from '../Icon';

const ReadTicks: React.FC = () => (
  <span className="inline-flex items-center justify-center w-4 h-4 rounded-full bg-white">
    <Icon name="checkDouble" size={11} strokeWidth={3} className="!text-[#1d8cf0]" />
  </span>
);

export default ReadTicks;
