// src/components/admin/AdminAIKeys.tsx
// Admin console → Receipt AI → API keys: replace the app's Claude or OpenAI key without a redeploy
// (backend/app/services/ai_keys.py). Write-only: a saved key is never shown again, only "…abcd".
// The server checks it with the provider before saving, stores it encrypted, and asks for the admin's
// password again. Removing it goes back to the key in the server's environment.

import React, { useState } from 'react';
import { toast } from 'react-toastify';
import { KeyRound } from 'lucide-react';
import { expenseService } from '../../services/expense.service';
import type { AdminAI, AIKeyStatus } from '../../services/expense.service';
import { parseApiError } from '../../utils/apiError';
import { confirmDialog } from '../organisms/ConfirmDialog';

const NAMES = { anthropic: 'Claude (Anthropic)', openai: 'OpenAI' } as const;
type Provider = keyof typeof NAMES;
const input = 'h-9 px-2.5 rounded-lg border border-muted-300 bg-white text-sm outline-none focus:border-primary-500';

const where = (k: AIKeyStatus) =>
  k.source === 'console' ? `Key set here ${k.console_key?.masked ?? ''}${k.console_key?.set_at ? ` on ${new Date(k.console_key.set_at).toLocaleDateString()}` : ''}`
    : k.source === 'server' ? 'Using the key in the server’s environment'
      : 'No key: scanning with this provider is off';

const AdminAIKeys: React.FC<{ data: AdminAI; onChange: (d: AdminAI) => void }> = ({ data, onChange }) => {
  const [editing, setEditing] = useState<Provider | null>(null);
  const [mode, setMode] = useState<'set' | 'remove'>('set');
  const [key, setKey] = useState('');
  const [password, setPassword] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);

  const close = () => { setEditing(null); setKey(''); setPassword(''); setReason(''); };

  const open = (provider: Provider, next: 'set' | 'remove') => { close(); setEditing(provider); setMode(next); };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editing) return;
    if (mode === 'remove' && !(await confirmDialog({
      title: 'Remove this key?',
      message: data.keys[editing].server_key ? 'Scans go back to the key in the server’s environment.'
        : 'The server has no key of its own: scanning with this provider stops.',
      confirmText: 'Remove', danger: true,
    }))) return;
    setBusy(true);
    try {
      if (mode === 'set') {
        onChange(await expenseService.adminSetKey(editing, key.trim(), password, reason.trim()));
        toast.success('Key saved. Scans use it from now on');
      } else {
        onChange(await expenseService.adminRemoveKey(editing, password, reason.trim()));
        toast.success('Key removed');
      }
      close();
    } catch (error) {
      toast.error(parseApiError(error));
    } finally {
      setBusy(false);
      setPassword('');
    }
  };

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <KeyRound className="w-4 h-4 text-primary-700" />
        <h3 className="text-base font-semibold text-muted-900">API keys</h3>
      </div>
      <p className="text-sm text-muted-500">
        Checked with the provider before saving, stored encrypted, and never shown again. Changing a key here takes effect on the
        next scan; no redeploy needed. Without one here, scans use the key in the server’s environment.
      </p>
      {(Object.keys(NAMES) as Provider[]).map((provider) => {
        const k = data.keys[provider];
        return (
          <div key={provider} className="rounded-xl border border-muted-200 p-3 space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-sm text-muted-900 flex-1">{NAMES[provider]}</span>
              {editing !== provider && (
                <button type="button" onClick={() => open(provider, 'set')} className="text-sm font-semibold text-primary-700 hover:underline">
                  {k.console_key ? 'Replace key' : 'Set key'}
                </button>
              )}
              {k.console_key && editing !== provider && (
                <button type="button" onClick={() => open(provider, 'remove')} className="text-sm font-semibold text-danger-600 hover:underline">Remove</button>
              )}
            </div>
            <p className={`text-xs ${k.source ? 'text-muted-500' : 'text-warning-700'}`}>{where(k)}</p>
            {k.console_key && !k.console_key.readable && (
              <p className="text-xs text-warning-700">The key saved here can’t be decrypted (the server’s encryption secret changed). Set it again.</p>
            )}
            {editing === provider && (
              <form onSubmit={submit} className="grid gap-2 sm:grid-cols-2" autoComplete="off">
                {mode === 'set' && <input type="password" value={key} onChange={(e) => setKey(e.target.value)} placeholder={provider === 'anthropic' ? 'sk-ant-…' : 'sk-…'}
                  autoComplete="off" spellCheck={false} aria-label="New API key" className={`${input} sm:col-span-2 font-mono`} required />}
                <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="Your password"
                  autoComplete="current-password" aria-label="Your password" className={input} required />
                <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder={mode === 'set' ? 'Why (admin log), e.g. rotating the key' : 'Why (admin log)'}
                  minLength={3} maxLength={500} aria-label="Reason" className={input} required />
                <div className="flex gap-2 sm:col-span-2">
                  <button type="submit" disabled={busy || (mode === 'set' && !key.trim()) || !password || reason.trim().length < 3}
                    className={`h-9 px-4 rounded-lg text-white text-sm font-semibold disabled:opacity-50 ${mode === 'set' ? 'bg-primary-600 hover:bg-primary-700' : 'bg-danger-600 hover:bg-danger-700'}`}>
                    {mode === 'remove' ? (busy ? 'Removing…' : 'Remove key') : busy ? 'Checking the key…' : 'Check and save'}
                  </button>
                  <button type="button" onClick={close} className="h-9 px-4 rounded-lg text-sm font-semibold text-muted-700 hover:bg-muted-100">Cancel</button>
                </div>
              </form>
            )}
          </div>
        );
      })}
    </div>
  );
};

export default AdminAIKeys;
