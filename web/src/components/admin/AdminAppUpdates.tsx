// src/components/admin/AdminAppUpdates.tsx
// Admin console → App updates (Android): the latest version on Google Play and the oldest one the
// server still works with (the apps check both: backend/app/services/app_release.py), how many
// phones are behind, and a one-time reminder to update for those phones only.

import React, { useEffect, useState } from 'react';
import { toast } from 'react-toastify';
import { BellRing, Smartphone } from 'lucide-react';
import { adminService } from '../../services/admin.service';
import type { AppRelease } from '../../services/admin.service';
import { parseApiError } from '../../utils/apiError';
import { confirmDialog } from '../organisms/ConfirmDialog';

const input = 'h-9 px-2.5 rounded-lg border border-muted-300 bg-white text-sm outline-none focus:border-primary-500';
const label = 'text-xs font-semibold text-muted-700';
const whole = (text: string) => (/^\d+$/.test(text.trim()) ? Number(text.trim()) : NaN);

const AdminAppUpdates: React.FC = () => {
  const [release, setRelease] = useState<AppRelease | null>(null);
  const [latest, setLatest] = useState('');
  const [latestName, setLatestName] = useState('');
  const [minimum, setMinimum] = useState('');
  const [message, setMessage] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState<'save' | 'remind' | null>(null);

  const show = (r: AppRelease) => {
    setRelease(r);
    setLatest(String(r.latest_version_code || ''));
    setLatestName(r.latest_version_name);
    setMinimum(String(r.min_version_code || '0'));
  };

  useEffect(() => { adminService.appRelease().then(show).catch((e) => toast.error(parseApiError(e))); }, []);
  if (!release) return <p className="text-sm text-muted-500">Loading…</p>;

  const save = async () => {
    const body = { latest_version_code: whole(latest), latest_version_name: latestName.trim(), min_version_code: whole(minimum || '0') };
    if (Number.isNaN(body.latest_version_code) || Number.isNaN(body.min_version_code)) return toast.error('Versions are whole numbers (the versionCode)');
    if (body.min_version_code > body.latest_version_code) return toast.error("The minimum can't be newer than the latest version");
    if (body.min_version_code > release.min_version_code && !(await confirmDialog({
      title: `Require version ${body.min_version_code}?`,
      message: 'Phones below it will only see "Update required" until they update from Google Play.',
      confirmText: 'Require it', danger: true,
    }))) return;
    setBusy('save');
    try {
      show(await adminService.saveAppRelease(body));
      toast.success('Saved');
    } catch (e) {
      toast.error(parseApiError(e));
    } finally {
      setBusy(null);
    }
  };

  const remind = async () => {
    if (reason.trim().length < 3) return toast.error('Say why (for the admin log)');
    if (!(await confirmDialog({
      title: `Send to ${release.outdated.phones} phones?`,
      message: 'Each gets a notification to update, once for this version. This can\'t be undone.',
      confirmText: 'Send',
    }))) return;
    setBusy('remind');
    try {
      show(await adminService.remindToUpdate(message.trim() || null, reason.trim()));
      toast.success(`Reminder sent to ${release.outdated.phones} phones`);
      setReason('');
    } catch (e) {
      toast.error(parseApiError(e));
    } finally {
      setBusy(null);
    }
  };

  const { outdated } = release;
  const canRemind = release.latest_version_code > 0 && outdated.phones > 0 && !release.reminder_sent_at;

  return (
    <div className="space-y-4 max-w-3xl">
      <section className="card p-4 sm:p-6 space-y-4">
        <div className="flex items-start gap-3">
          <span className="grid place-items-center w-10 h-10 flex-shrink-0 rounded-[11px] bg-primary-50 text-primary-700"><Smartphone className="w-5 h-5" /></span>
          <div className="flex-1">
            <h2 className="text-lg font-semibold text-muted-900">Android app versions</h2>
            <p className="text-sm text-muted-500">
              Set the latest version once it's live on Google Play: phones below it get Google Play's in-app update on the chat list.
              Below the minimum, the app shows only "Update required". Use the versionCode (android/app/build.gradle), not the name.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-end gap-4">
          <label className="flex flex-col gap-1">
            <span className={label}>Latest versionCode</span>
            <input value={latest} inputMode="numeric" onChange={(e) => setLatest(e.target.value)} className={`${input} w-28 tabular-nums`} placeholder="15" />
          </label>
          <label className="flex flex-col gap-1">
            <span className={label}>Its name</span>
            <input value={latestName} maxLength={40} onChange={(e) => setLatestName(e.target.value)} className={`${input} w-36`} placeholder="0.9.13-beta" />
          </label>
          <label className="flex flex-col gap-1">
            <span className={label}>Minimum versionCode (0: none)</span>
            <input value={minimum} inputMode="numeric" onChange={(e) => setMinimum(e.target.value)} className={`${input} w-28 tabular-nums`} />
          </label>
          <button type="button" onClick={save} disabled={busy !== null}
            className="h-9 px-4 rounded-lg bg-primary-600 hover:bg-primary-700 text-white text-sm font-semibold disabled:opacity-50">
            {busy === 'save' ? 'Saving…' : 'Save'}
          </button>
        </div>
      </section>

      <section className="card p-4 sm:p-6 space-y-3">
        <div className="flex items-start gap-3">
          <span className="grid place-items-center w-10 h-10 flex-shrink-0 rounded-[11px] bg-primary-50 text-primary-700"><BellRing className="w-5 h-5" /></span>
          <div className="flex-1">
            <h3 className="text-base font-semibold text-muted-900">Remind to update</h3>
            <p className="text-sm text-muted-500">
              A notification to every Android phone below the latest version, and a notice in their Settings → Notices. Once per version;
              phones that already updated don't get it. Apps from before version reporting (0.9.11 and older) count as out of date.
            </p>
          </div>
        </div>
        {release.latest_version_code > 0 ? (
          <p className="text-sm text-muted-800">
            <strong>{outdated.phones.toLocaleString()}</strong> phone{outdated.phones === 1 ? '' : 's'} ({outdated.people.toLocaleString()} {outdated.people === 1 ? 'person' : 'people'}) behind {release.latest_version_name || release.latest_version_code}
            {outdated.versions.length > 0 && (
              <span className="text-muted-500">
                {' · '}{outdated.versions.map((v) => `${v.version_code ?? 'unknown'}: ${v.phones}`).join(', ')}
              </span>
            )}
          </p>
        ) : (
          <p className="text-sm text-muted-500">Set the latest version first.</p>
        )}
        {release.reminder_sent_at ? (
          <p className="text-sm text-success-700">Reminder for this version sent {new Date(release.reminder_sent_at).toLocaleString()}.</p>
        ) : (
          <>
            <label className="flex flex-col gap-1">
              <span className={label}>Message (optional)</span>
              <textarea value={message} maxLength={240} rows={2} onChange={(e) => setMessage(e.target.value)} placeholder={release.default_message}
                className="px-2.5 py-2 rounded-lg border border-muted-300 bg-white text-sm outline-none focus:border-primary-500" />
            </label>
            <label className="flex flex-col gap-1">
              <span className={label}>Why (admin log)</span>
              <input value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} className={input} placeholder="e.g. 0.9.13 fixes a crash" />
            </label>
            <button type="button" onClick={remind} disabled={!canRemind || busy !== null}
              className="h-9 px-4 rounded-lg bg-primary-600 hover:bg-primary-700 text-white text-sm font-semibold disabled:opacity-50">
              {busy === 'remind' ? 'Sending…' : `Send to ${outdated.phones.toLocaleString()} phone${outdated.phones === 1 ? '' : 's'}`}
            </button>
          </>
        )}
      </section>
    </div>
  );
};

export default AdminAppUpdates;
