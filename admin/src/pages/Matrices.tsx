import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import { api, upload, type Matrix, type MatrixSummary } from '../api';
import { Drawer, Empty, ErrorNote, PageHead, TextField, formatDate, useCan, useToast } from '../ui';

const MATRICES_KEY = ['matrices'] as const;

export function Matrices() {
  const can = useCan();
  const toast = useToast();
  const queryClient = useQueryClient();
  const matrices = useQuery({ queryKey: MATRICES_KEY, queryFn: () => api<MatrixSummary[]>('/matrices') });
  const [name, setName] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [inputKey, setInputKey] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const [lastUpload, setLastUpload] = useState<Matrix | null>(null);

  const send = useMutation({
    mutationFn: () => upload<Matrix>('/matrices', file as File, { name: name.trim() }),
    onSuccess: async (saved) => {
      setLastUpload(saved);
      setFile(null);
      setInputKey((key) => key + 1);
      await queryClient.invalidateQueries({ queryKey: MATRICES_KEY });
      toast(
        saved.unmatched_count
          ? `Saved ${saved.name}; ${saved.unmatched_count} row(s) need a look.`
          : `Saved ${saved.name}: ${saved.seat_total} seats in ${saved.committee_count} committees.`,
      );
    },
  });

  return (
    <>
      <PageHead
        subtitle="A conference’s country matrix: committee, country or portfolio, and seats. Event allocations and Class Mode read it by name. Countries are matched by ISO code, whatever the spelling."
        title="Conference matrices"
      />
      {can.editContent ? (
        <div className="card" style={{ display: 'grid', gap: 12 }}>
          <div className="matrix-upload">
            <TextField hint="Uploading again under the same name replaces it." label="Name" maxLength={160} onChange={setName} value={name} />
            <div className="field">
              <label htmlFor="matrix-file">Spreadsheet (.xlsx or .csv)</label>
              <input
                accept=".xlsx,.csv"
                id="matrix-file"
                key={inputKey}
                onChange={(event) => setFile(event.target.files?.[0] ?? null)}
                type="file"
              />
              <span className="hint">Columns: Committee, Country (or Portfolio), Seats. A blank committee repeats the one above.</span>
            </div>
            <button
              className="btn btn-primary"
              disabled={!file || name.trim().length < 2 || send.isPending}
              onClick={() => send.mutate()}
              type="button"
            >
              {send.isPending ? 'Uploading…' : 'Upload matrix'}
            </button>
          </div>
          <ErrorNote error={send.error} />
          {lastUpload ? <UnmatchedReport matrix={lastUpload} /> : null}
        </div>
      ) : null}
      <ErrorNote error={matrices.error} />
      <div className="card table-card">
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Matrix</th>
                <th className="num">Committees</th>
                <th className="num">Seats</th>
                <th className="num">To check</th>
                <th className="hide-sm">Uploaded</th>
              </tr>
            </thead>
            <tbody>
              {matrices.data?.map((item) => (
                <tr className="clickable" key={item.id} onClick={() => setOpenId(item.id)}>
                  <td>
                    <div className="title">{item.name}</div>
                    <div className="sub">
                      <span className="mono">{item.slug}</span> · {item.filename}
                    </div>
                  </td>
                  <td className="num">{item.committee_count}</td>
                  <td className="num">{item.seat_total}</td>
                  <td className="num">{item.unmatched_count}</td>
                  <td className="hide-sm">{formatDate(item.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {matrices.isPending ? <Empty>Loading…</Empty> : !matrices.data?.length ? <Empty>No matrices uploaded yet.</Empty> : null}
      </div>
      {openId ? <MatrixDrawer id={openId} onClose={() => setOpenId(null)} /> : null}
    </>
  );
}

function UnmatchedReport({ matrix }: { matrix: Matrix }) {
  if (!matrix.unmatched.length) {
    return (
      <div className="alert alert-success" role="status">
        Every row matched: {matrix.seat_total} seats in {matrix.committee_count} committees.
      </div>
    );
  }
  return (
    <div className="alert alert-warn" role="status">
      <strong>
        {matrix.unmatched.length} row{matrix.unmatched.length === 1 ? '' : 's'} to check in “{matrix.name}”:
      </strong>
      <ul>
        {matrix.unmatched.map((item) => (
          <li key={`${item.row}-${item.seat}`}>
            Row {item.row} · {item.committee || '—'} · <strong>{item.seat}</strong>: {item.reason}
          </li>
        ))}
      </ul>
    </div>
  );
}

function MatrixDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const can = useCan();
  const toast = useToast();
  const queryClient = useQueryClient();
  const matrix = useQuery({ queryKey: [...MATRICES_KEY, id], queryFn: () => api<Matrix>(`/matrices/${id}`) });
  const committees = useMemo(() => {
    const grouped = new Map<string, Matrix['rows']>();
    for (const row of matrix.data?.rows ?? []) grouped.set(row.committee, [...(grouped.get(row.committee) ?? []), row]);
    return [...grouped];
  }, [matrix.data]);
  const remove = useMutation({
    mutationFn: () => api<void>(`/matrices/${id}`, { method: 'DELETE' }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: MATRICES_KEY });
      toast('Matrix deleted.');
      onClose();
    },
  });

  return (
    <Drawer
      footer={
        can.editContent ? (
          <>
            <button
              className="btn btn-ghost"
              disabled={remove.isPending}
              onClick={() => window.confirm('Delete this matrix?') && remove.mutate()}
              type="button"
            >
              Delete
            </button>
            <span className="spacer" />
            <button className="btn btn-primary" onClick={onClose} type="button">
              Done
            </button>
          </>
        ) : null
      }
      onClose={onClose}
      subtitle={matrix.data ? `${matrix.data.seat_total} seats in ${matrix.data.committee_count} committees · ${matrix.data.slug}` : undefined}
      title={matrix.data?.name ?? 'Matrix'}
    >
      <ErrorNote error={matrix.error ?? remove.error} />
      {matrix.data ? <UnmatchedReport matrix={matrix.data} /> : <Empty>Loading…</Empty>}
      {committees.map(([committee, rows]) => (
        <div className="field" key={committee}>
          <span className="field-label">
            {committee} · {rows.reduce((total, row) => total + row.seats, 0)} seats
            {rows[0]?.committee_slug ? '' : ' · conference’s own committee'}
          </span>
          <div className="chips">
            {rows.map((row) => (
              <span className="tag" key={row.seat} title={row.kind === 'country' ? row.country_code?.toUpperCase() : 'Portfolio'}>
                {row.seat}
                {row.seats > 1 ? ` ×${row.seats}` : ''}
              </span>
            ))}
          </div>
        </div>
      ))}
    </Drawer>
  );
}
