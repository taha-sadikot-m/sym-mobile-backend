import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { api, query, type Page } from '../api';
import { Chips, Drawer, Empty, ErrorNote, Pager, SearchInput, SelectField, TextField, formatDate, useDebounced, useToast } from '../ui';

/** Founder C12/C13: SYM's imported students plus app users who signed up on their own. Test users never appear. */

export type InviteStatus = 'invite_pending' | 'invited' | 'consent_pending' | 'active' | 'declined';

export const STATUS_LABELS: Record<InviteStatus, string> = {
  invite_pending: 'Invite pending',
  invited: 'Invited',
  consent_pending: 'Consent pending',
  active: 'Active',
  declined: 'Declined',
};

const STATUS_TONE: Record<InviteStatus, string> = {
  invite_pending: 'status-draft',
  invited: 'status-in_review',
  consent_pending: 'status-in_review',
  active: 'status-published',
  declined: 'status-archived',
};

export type PersonRow = {
  key: string;
  student_id: string | null;
  user_id: number | null;
  name: string;
  school: string;
  grade: string;
  mun_count: number;
  events: string[];
  debates: number;
  feedback: number;
  improvement: number | null;
  status: InviteStatus;
  has_email: boolean;
  has_phone: boolean;
  invite_count: number;
  last_invited_at: string | null;
  invite_blocker: string | null;
  under_18: boolean;
};

type PersonDetail = {
  student: PersonRow;
  email: string | null;
  phone: string | null;
  joined_at: string | null;
  last_seen_at: string | null;
  reports: { id: string; source: string; title: string; overall: number | null; created_at: string }[];
};

type Scope = { scope: 'all' | 'school' | 'mun' | 'selected'; school?: string; mun?: string; min_muns?: number; keys?: string[] };
type Preview = { chosen: number; can_invite: number; to_parents: number; to_students: number; cannot: Record<string, number> };
type Sent = { sent: number; failed: number; to_parents: number; skipped: Record<string, number> };

const LIMIT = 50;

export const SOURCE_LABELS: Record<string, string> = {
  chanakya: 'Chanakya',
  academy: 'Academy',
  debate: 'Debate (live)',
  debate_ai: 'Debate vs AI',
  mun: 'MUN',
  translate: 'Translate',
};

export function exportUrl(params: Record<string, string | number | boolean | null | undefined>) {
  return `/admin/api/dashboard/export${query(params)}`;
}

export function signed(value: number | null) {
  if (value === null) return '—';
  return `${value > 0 ? '+' : ''}${value}`;
}

export function PeopleTable({ invite = false }: { invite?: boolean }) {
  const [q, setQ] = useState('');
  const [school, setSchool] = useState('');
  const [mun, setMun] = useState('');
  const [status, setStatus] = useState<'' | InviteStatus>('');
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<string | null>(null);
  const [inviting, setInviting] = useState(false);
  const search = useDebounced(q);
  const schoolFilter = useDebounced(school);
  const munFilter = useDebounced(mun);
  const filters = { q: search, school: schoolFilter, mun: munFilter, status };

  const people = useQuery({
    queryKey: ['people', filters, offset],
    queryFn: () => api<Page<PersonRow>>(`/dashboard/students${query({ ...filters, limit: LIMIT, offset })}`),
    placeholderData: keepPreviousData,
  });
  const reset = <T,>(set: (value: T) => void) => (value: T) => {
    set(value);
    setOffset(0);
  };

  return (
    <>
      <div className="toolbar">
        <SearchInput onChange={reset(setQ)} placeholder="Search name, email, phone or SYM id" value={q} />
        <input aria-label="School" className="search" onChange={(event) => reset(setSchool)(event.target.value)} placeholder="School" value={school} />
        <input aria-label="MUN" className="search" onChange={(event) => reset(setMun)(event.target.value)} placeholder="MUN, e.g. SYM MUN 2025" value={mun} />
        <a className="btn btn-ghost btn-sm" href={exportUrl({ table: 'students', ...filters })}>
          Download CSV
        </a>
        {invite ? (
          <button className="btn btn-primary btn-sm" onClick={() => setInviting(true)} type="button">
            Invite…
          </button>
        ) : null}
      </div>
      <Chips<'' | InviteStatus>
        label="Filter by status"
        onChange={reset(setStatus)}
        options={[{ value: '', label: 'Everyone' }, ...Object.entries(STATUS_LABELS).map(([value, label]) => ({ value: value as InviteStatus, label }))]}
        value={status}
      />
      <ErrorNote error={people.error} />
      <div className="card table-card">
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Student</th>
                <th className="hide-sm">School</th>
                <th className="num">MUNs</th>
                <th className="num">Debates</th>
                <th className="num">Feedback</th>
                <th className="num">Improvement</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {people.data?.items.map((row) => (
                <tr className="clickable" key={row.key} onClick={() => setOpen(row.key)}>
                  <td>
                    <div className="title">{row.name || '—'}</div>
                    <div className="sub">
                      {[row.student_id, row.grade && `Grade ${row.grade.replace(/^grade\s*/i, '')}`].filter(Boolean).join(' · ')}
                    </div>
                  </td>
                  <td className="hide-sm">{row.school || '—'}</td>
                  <td className="num">{row.mun_count}</td>
                  <td className="num">{row.debates}</td>
                  <td className="num">{row.feedback}</td>
                  <td className="num">{signed(row.improvement)}</td>
                  <td>
                    <span className={`status ${STATUS_TONE[row.status]}`}>{STATUS_LABELS[row.status]}</span>
                    {invite && row.invite_blocker && row.invite_blocker !== 'Already joined' && row.status !== 'declined' ? (
                      <div className="sub">{row.invite_blocker}</div>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {people.isPending ? <Empty>Loading…</Empty> : !people.data?.items.length ? <Empty>No students match.</Empty> : null}
        {people.data ? <Pager limit={LIMIT} offset={offset} onChange={setOffset} total={people.data.total} /> : null}
      </div>
      {open !== null ? <PersonDrawer id={open} onClose={() => setOpen(null)} /> : null}
      {inviting ? <InviteDrawer onClose={() => setInviting(false)} /> : null}
    </>
  );
}

function PersonDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const detail = useQuery({ queryKey: ['person', id], queryFn: () => api<PersonDetail>(`/dashboard/students/${encodeURIComponent(id)}`) });
  const data = detail.data;
  const row = data?.student;
  return (
    <Drawer onClose={onClose} subtitle={row ? STATUS_LABELS[row.status] : undefined} title={row?.name || 'Student'}>
      <ErrorNote error={detail.error} />
      {data && row ? (
        <>
          <div className="card">
            <dl className="facts">
              <dt>SYM id</dt>
              <dd>{row.student_id ?? '—'}</dd>
              <dt>School</dt>
              <dd>{row.school || '—'}</dd>
              <dt>Grade</dt>
              <dd>
                {row.grade || '—'} {row.under_18 ? <span className="muted">· treated as under 18</span> : null}
              </dd>
              <dt>MUNs with SYM</dt>
              <dd>
                {row.mun_count}
                {row.events.length ? <span className="muted"> · {row.events.join(', ')}</span> : null}
              </dd>
              <dt>Email</dt>
              <dd>{data.email ?? '—'}</dd>
              <dt>Phone</dt>
              <dd>{data.phone ?? '—'}</dd>
              <dt>Invites</dt>
              <dd>
                {row.invite_count ? `${row.invite_count} sent, last ${formatDate(row.last_invited_at)}` : 'None yet'}
                {row.invite_blocker && row.invite_blocker !== 'Already joined' ? <span className="muted"> · {row.invite_blocker}</span> : null}
              </dd>
              <dt>Active since</dt>
              <dd>{formatDate(data.joined_at)}</dd>
              <dt>Last seen</dt>
              <dd>{formatDate(data.last_seen_at)}</dd>
              <dt>Practice</dt>
              <dd>
                {row.debates} debates · {row.feedback} feedback reports · improvement {signed(row.improvement)}
              </dd>
            </dl>
          </div>
          <div className="card">
            <div className="card-head">
              <h3>Report history</h3>
              <span className="muted">Read-only</span>
            </div>
            {!data.reports.length ? (
              <Empty>No feedback reports yet.</Empty>
            ) : (
              <table>
                <tbody>
                  {data.reports.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <div>{SOURCE_LABELS[item.source] ?? item.source}</div>
                        <div className="sub">{item.title}</div>
                      </td>
                      <td className="num">{item.overall ?? '—'}</td>
                      <td className="num">{formatDate(item.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </>
      ) : (
        <Empty>Loading…</Empty>
      )}
    </Drawer>
  );
}

function InviteDrawer({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [scope, setScope] = useState<Scope['scope']>('all');
  const [school, setSchool] = useState('');
  const [mun, setMun] = useState('');
  const [minMuns, setMinMuns] = useState('');
  const body: Scope =
    scope === 'school'
      ? { scope, school }
      : scope === 'mun'
        ? { scope, mun: mun || undefined, min_muns: Number(minMuns) || undefined }
        : { scope: 'all' };
  const ready = scope === 'all' || (scope === 'school' ? !!school.trim() : !!mun.trim() || Number(minMuns) > 0);
  const preview = useQuery({
    queryKey: ['invite-preview', body],
    queryFn: () => api<Preview>('/invites/preview', { method: 'POST', body }),
    enabled: ready,
  });
  const send = useMutation({
    mutationFn: () => api<Sent>('/invites/send', { method: 'POST', body }),
    onSuccess: async (result) => {
      await queryClient.invalidateQueries({ queryKey: ['people'] });
      await queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      toast(`${result.sent} invite${result.sent === 1 ? '' : 's'} sent (${result.to_parents} to parents).${result.failed ? ` ${result.failed} failed.` : ''}`, result.failed ? 'error' : 'ok');
      onClose();
    },
  });
  const data = preview.data;

  return (
    <Drawer
      footer={
        <button
          className="btn btn-primary"
          disabled={!ready || !data?.can_invite || send.isPending}
          onClick={() => window.confirm(`Send ${data?.can_invite ?? 0} invites now?`) && send.mutate()}
          type="button"
        >
          {send.isPending ? 'Sending…' : `Send ${data?.can_invite ?? 0} invites`}
        </button>
      }
      onClose={onClose}
      subtitle="Email only for now. Under-18s (or grade unknown): the email goes to the parent and asks consent."
      title="Invite students"
    >
      <ErrorNote error={preview.error ?? send.error} />
      <SelectField
        label="Who"
        onChange={(value) => setScope(value as Scope['scope'])}
        options={[
          { value: 'all', label: 'Everyone who can be invited' },
          { value: 'school', label: 'One school' },
          { value: 'mun', label: 'By MUN' },
        ]}
        value={scope}
      />
      {scope === 'school' ? <TextField label="School" onChange={setSchool} value={school} /> : null}
      {scope === 'mun' ? (
        <>
          <TextField hint="Matched within each student’s MUN list." label="MUN name" onChange={setMun} value={mun} />
          <TextField hint="Or: everyone with at least this many MUNs." label="At least … MUNs" onChange={setMinMuns} value={minMuns} />
        </>
      ) : null}
      <div className="card">
        {!ready ? (
          <Empty>Choose who to invite.</Empty>
        ) : !data ? (
          <Empty>Checking…</Empty>
        ) : (
          <dl className="facts">
            <dt>Chosen</dt>
            <dd>{data.chosen}</dd>
            <dt>Can be invited now</dt>
            <dd>
              <strong>{data.can_invite}</strong> · {data.to_parents} to parents, {data.to_students} to students
            </dd>
            {Object.entries(data.cannot).map(([label, count]) => (
              <div key={label} style={{ display: 'contents' }}>
                <dt>{label}</dt>
                <dd>{count}</dd>
              </div>
            ))}
          </dl>
        )}
      </div>
      <p className="muted">
        A new invite can go out 3 days after the last one, at most 3 times. 30 days after the last invite with no answer, the student is marked declined
        and their contact details are deleted.
      </p>
    </Drawer>
  );
}
