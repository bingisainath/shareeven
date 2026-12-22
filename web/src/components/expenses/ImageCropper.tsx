// src/components/expenses/ImageCropper.tsx
// Crop a receipt photo before it's uploaded: drag the corners (or the whole box), then "Crop".
// Done on a canvas in the browser, so only the cropped part is uploaded and read.

import React, { useEffect, useRef, useState } from 'react';

interface Box { x: number; y: number; w: number; h: number } // 0..1 of the photo

const MIN = 0.08; // smallest box, as a part of the photo
type Drag = { mode: 'move' | 'nw' | 'ne' | 'sw' | 'se'; startX: number; startY: number; box: Box };

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

/** The part of the photo inside `box`, as a JPEG file with the original name. */
export async function cropFile(file: File, image: HTMLImageElement, box: Box): Promise<File> {
  const sx = Math.round(box.x * image.naturalWidth);
  const sy = Math.round(box.y * image.naturalHeight);
  const sw = Math.max(1, Math.round(box.w * image.naturalWidth));
  const sh = Math.max(1, Math.round(box.h * image.naturalHeight));
  const canvas = document.createElement('canvas');
  canvas.width = sw;
  canvas.height = sh;
  canvas.getContext('2d')!.drawImage(image, sx, sy, sw, sh, 0, 0, sw, sh);
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.92));
  if (!blob) throw new Error("Couldn't crop this photo");
  const name = file.name.replace(/\.[^.]+$/, '') + '.jpg';
  return new File([blob], name, { type: 'image/jpeg', lastModified: Date.now() });
}

interface Props {
  file: File;
  onDone: (cropped: File) => void;
  onCancel: () => void;
}

const ImageCropper: React.FC<Props> = ({ file, onDone, onCancel }) => {
  const [src, setSrc] = useState('');
  const [box, setBox] = useState<Box>({ x: 0.05, y: 0.05, w: 0.9, h: 0.9 });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const frame = useRef<HTMLDivElement>(null);
  const image = useRef<HTMLImageElement>(null);
  const drag = useRef<Drag | null>(null);

  useEffect(() => {
    const url = URL.createObjectURL(file);
    setSrc(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onCancel(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onCancel]);

  const begin = (mode: Drag['mode']) => (e: React.PointerEvent) => {
    e.preventDefault();
    e.stopPropagation();
    (e.target as Element).setPointerCapture(e.pointerId);
    drag.current = { mode, startX: e.clientX, startY: e.clientY, box };
  };

  const move = (e: React.PointerEvent) => {
    const d = drag.current;
    const rect = frame.current?.getBoundingClientRect();
    if (!d || !rect) return;
    const dx = (e.clientX - d.startX) / rect.width;
    const dy = (e.clientY - d.startY) / rect.height;
    const b = d.box;
    if (d.mode === 'move') {
      setBox({ ...b, x: clamp(b.x + dx, 0, 1 - b.w), y: clamp(b.y + dy, 0, 1 - b.h) });
      return;
    }
    let { x, y } = b;
    let right = b.x + b.w;
    let bottom = b.y + b.h;
    if (d.mode.includes('w')) x = clamp(b.x + dx, 0, right - MIN);
    if (d.mode.includes('e')) right = clamp(right + dx, x + MIN, 1);
    if (d.mode.includes('n')) y = clamp(b.y + dy, 0, bottom - MIN);
    if (d.mode.includes('s')) bottom = clamp(bottom + dy, y + MIN, 1);
    setBox({ x, y, w: right - x, h: bottom - y });
  };

  const end = () => { drag.current = null; };

  const done = async () => {
    if (!image.current) return;
    setBusy(true);
    try {
      onDone(await cropFile(file, image.current, box));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't crop this photo");
      setBusy(false);
    }
  };

  const handle = (mode: 'nw' | 'ne' | 'sw' | 'se', style: React.CSSProperties) => (
    <span
      onPointerDown={begin(mode)}
      aria-hidden
      className="absolute w-6 h-6 -m-3 rounded-full bg-white border-2 border-primary-600 shadow touch-none"
      style={{ ...style, cursor: `${mode}-resize` }}
    />
  );

  return (
    <div className="fixed inset-0 z-[60] flex flex-col bg-black/90" role="dialog" aria-modal="true" aria-label="Crop photo">
      <div className="flex-1 min-h-0 flex items-center justify-center p-4" onPointerMove={move} onPointerUp={end} onPointerCancel={end}>
        {src && (
          <div ref={frame} className="relative max-w-full max-h-full select-none touch-none">
            <img ref={image} src={src} alt="Receipt to crop" draggable={false} className="block max-w-full max-h-[calc(100vh-8rem)] object-contain" />
            {/* The box; its shadow dims everything outside it */}
            <div
              onPointerDown={begin('move')}
              className="absolute border-2 border-white cursor-move touch-none"
              style={{
                left: `${box.x * 100}%`, top: `${box.y * 100}%`, width: `${box.w * 100}%`, height: `${box.h * 100}%`,
                boxShadow: '0 0 0 9999px rgba(0,0,0,0.55)',
              }}
            >
              {handle('nw', { left: 0, top: 0 })}
              {handle('ne', { right: 0, top: 0 })}
              {handle('sw', { left: 0, bottom: 0 })}
              {handle('se', { right: 0, bottom: 0 })}
            </div>
          </div>
        )}
      </div>
      <div className="flex items-center justify-between gap-3 px-4 py-3 bg-black text-white">
        <p className="text-sm text-white/70">{error || 'Drag the corners to just the receipt'}</p>
        <div className="flex gap-2">
          <button type="button" onClick={onCancel} className="px-4 py-2 rounded-lg bg-white/10 hover:bg-white/20 font-medium">Cancel</button>
          <button type="button" onClick={() => setBox({ x: 0, y: 0, w: 1, h: 1 })} className="px-4 py-2 rounded-lg bg-white/10 hover:bg-white/20 font-medium">Reset</button>
          <button type="button" onClick={done} disabled={busy || !src} className="px-4 py-2 rounded-lg bg-primary-600 hover:bg-primary-700 font-semibold disabled:opacity-50">
            {busy ? 'Cropping…' : 'Crop'}
          </button>
        </div>
      </div>
    </div>
  );
};

export default ImageCropper;
