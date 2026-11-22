import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import { api, type Membership, type MembershipPage } from '../api';
import { Drawer, Empty, ErrorNote, PageHead, TextArea, TextField, useCan, useToast } from '../ui';
import { COMMITTEES_KEY } from './Committees';
import { COUNTRIES_KEY, useCountries } from './Countries';

export const MEMBERSHIPS_KEY = ['memberships'] as const;

export function useMemberships() {
  return useQuery({ queryKey: MEMBERSHIPS_KEY, queryFn: () => api<MembershipPage>('/memberships'), staleTime: 60_000 });
}

const KIND_LABELS: Record<Membership['kind'], string> = {
  all: 'All UN members',
  un_body: 'UN body',
  group: 'Group',
};

export function formatDay(iso: string) {
  return new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { dateStyle: 'medium' });
}

export function Memberships() {
  const memberships = useMemberships();
  const [editing, setEditing] = useState<Membership | null>(null);
  const due = memberships.data?.items.filter((item) => item.due) ?? [];

  return (
    <>
      <PageHead
        subtitle="Who sits on each UN body and in each group. Committees that follow a list seat exactly these countries. Check each list against its official page; the UNSC, ECOSOC and UNHRC change every 1 January."
        title="Memberships"
      />
      <ErrorNote error={memberships.error} />
      {due.length ? (
        <div className="alert alert-warn" role="status">
          <strong>Membership needs checking:</strong> {due.map((item) => item.abbr).join(', ')}. Open each list, compare it with
          the official page, then confirm or edit it.
        </div>
      ) : null}
      <div className="card table-card">
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>List</th>
                <th className="num">Members</th>
                <th className="hide-sm">Source</th>
                <th>Last checked</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {memberships.data?.items.map((item) => (
                <tr className="clickable" key={item.slug} onClick={() => setEditing(item)}>
                  <td>
                    <div className="title">
                      {item.abbr} <span className="muted">· {KIND_LABELS[item.kind]}</span>
                    </div>
                    <div className="sub">
                      {item.name}
                      {item.committees.length ? ` · seats ${item.committees.join(', ')}` : ''}
                    </div>
                  </td>
                  <td className="num">{item.member_count}</td>
                  <td className="hide-sm">
                    {item.source_url ? (
                      <a href={item.source_url} onClick={(event) => event.stopPropagation()} rel="noreferrer" target="_blank">
                        {new URL(item.source_url).hostname.replace(/^www\./, '')}
                      </a>
                    ) : (
                      '—'
                    )}
                  </td>
                  <td>{formatDay(item.last_checked)}</td>
                  <td>
                    {item.due ? (
                      <span className="pill pill-bad" title={item.due_reason ?? undefined}>
                        Needs checking
                      </span>
                    ) : (
                      <span className="pill pill-ok">Up to date</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {memberships.isPending ? <Empty>Loading…</Empty> : null}
      </div>
      {editing ? <MembershipDrawer item={editing} key={editing.slug} onClose={() => setEditing(null)} /> : null}
    </>
  );
}

function MembershipDrawer({ item, onClose }: { item: Membership; onClose: () => void }) {
  const can = useCan();
  const toast = useToast();
  const queryClient = useQueryClient();
  const countries = useCountries();
  const readOnly = !can.editContent;
  const names = useMemo(() => new Map((countries.data ?? []).map((country) => [country.code, country.name])), [countries.data]);
  const initialMembers = useMemo(
    () => item.members.map((code) => names.get(code) ?? code.toUpperCase()).sort().join('\n'),
    [item.members, names],
  );
  const [members, setMembers] = useState<string | null>(null);
  const [sourceUrl, setSourceUrl] = useState(item.source_url);
  const [notes, setNotes] = useState(item.notes);
  const text = members ?? initialMembers;
  const entries = text
    .split(/[\n,;]+/)
    .map((entry) => entry.trim())
    .filter(Boolean);

  const refresh = async (saved: Membership, message: string) => {
    queryClient.setQueryData<MembershipPage>(MEMBERSHIPS_KEY, (page) =>
      page
        ? {
            items: page.items.map((entry) => (entry.slug === saved.slug ? saved : entry)),
            due_count: page.items.filter((entry) => (entry.slug === saved.slug ? saved.due : entry.due)).length,
          }
        : page,
    );
    await queryClient.invalidateQueries({ queryKey: COMMITTEES_KEY });
    await queryClient.invalidateQueries({ queryKey: COUNTRIES_KEY });
    toast(message);
    onClose();
  };

  const confirm = useMutation({
    mutationFn: () => api<Membership>(`/memberships/${item.slug}/confirm`, { method: 'POST', body: { source_url: sourceUrl, notes } }),
    onSuccess: (saved) => refresh(saved, `${saved.abbr} confirmed as checked today.`),
  });
  const save = useMutation({
    mutationFn: () =>
      api<Membership>(`/memberships/${item.slug}`, { method: 'PUT', body: { members: entries, source_url: sourceUrl, notes } }),
    onSuccess: (saved) => refresh(saved, `Saved ${saved.member_count} members of ${saved.abbr}.`),
  });

  return (
    <Drawer
      footer={
        readOnly ? (
          <span className="muted">Your role can view memberships but not change them.</span>
        ) : (
          <>
            <span className="spacer" />
            <button className="btn btn-ghost" disabled={confirm.isPending} onClick={() => confirm.mutate()} type="button">
              {confirm.isPending ? 'Confirming…' : 'Members are right — checked today'}
            </button>
            <button
              className="btn btn-primary"
              disabled={members === null || !entries.length || save.isPending}
              onClick={() => save.mutate()}
              type="button"
            >
              {save.isPending ? 'Saving…' : `Save ${entries.length} members`}
            </button>
          </>
        )
      }
      onClose={onClose}
      subtitle={`${item.member_count} members · last checked ${formatDay(item.last_checked)}${item.committees.length ? ` · seats ${item.committees.join(', ')}` : ''}`}
      title={item.name}
    >
      <ErrorNote error={confirm.error ?? save.error} />
      {item.due ? (
        <div className="alert alert-warn" role="status">
          {item.due_reason}
        </div>
      ) : null}
      <TextField disabled={readOnly} hint="The official page to check this list against." label="Source" maxLength={500} onChange={setSourceUrl} value={sourceUrl} />
      {sourceUrl ? (
        <p className="muted">
          <a href={sourceUrl} rel="noreferrer" target="_blank">
            Open the official page
          </a>
        </p>
      ) : null}
      <TextArea
        disabled={readOnly}
        hint="One country per line. Names in any common spelling (Viet Nam or Vietnam, Türkiye or Turkey) or ISO codes; each is matched to its ISO code."
        label={`Members (${entries.length})`}
        onChange={setMembers}
        rows={14}
        value={text}
      />
      <TextArea disabled={readOnly} label="Notes" maxLength={2000} onChange={setNotes} rows={4} value={notes} />
    </Drawer>
  );
}
