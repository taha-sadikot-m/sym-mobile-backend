import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { api, query, type Page, type Setting } from '../api';
import { Empty, ErrorNote, NumberField, PageHead, Pager, SearchInput, SelectField, TextField, formatDate, useCan, useDebounced, useToast } from '../ui';
import { SettingCard } from './Settings';

const LIMIT = 50;

type Overview = {
  paying: Record<string, number>;
  trials: number;
  school: number;
  promo: number;
  revenue_this_month_inr: Record<string, number>;
  purchases_this_month: number;
  launch_offer_active: boolean;
  launch_offer_ends: string | null;
  play_configured: boolean;
  web_configured: boolean;
};

type EntitlementRow = {
  id: string;
  user_id: number;
  student: string;
  email: string;
  plan: string;
  status: string;
  live: boolean;
  source: string;
  product_id: string | null;
  renews_at: string | null;
  trial_ends_at: string | null;
  note: string | null;
  created_at: string;
};

type PurchaseRow = {
  id: string;
  user_id: number;
  student: string;
  product: string;
  provider: string;
  status: string;
  amount_inr: number;
  paid_by_parent: boolean;
  test: boolean;
  created_at: string;
};

const PLAN_LABELS: Record<string, string> = { chanakya: 'Chanakya Unlimited', mun: 'MUN Plan', bundle: 'Both plans' };
const SOURCE_LABELS: Record<string, string> = { play: 'Google Play', apple: 'App Store', web: 'Web (Razorpay)', school: 'School', promo: 'Promo' };
const STATUS_LABELS: Record<string, string> = { active: 'Active', trialing: 'Free trial', cancelled: 'Cancelled (until end date)', expired: 'Ended' };
const PURCHASE_LABELS: Record<string, string> = { paid: 'Paid', trial: 'Trial started', link_sent: 'Link sent to parent', refunded: 'Refunded' };

const rupees = (value: number) => `₹${value.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`;

/** Plans & payments (founder C6): who pays, the plan settings, granting school or promo plans, and purchases. */
export function Plans() {
  const can = useCan();
  const overview = useQuery({ queryKey: ['plans', 'overview'], queryFn: () => api<Overview>('/plans/overview') });
  const settings = useQuery({ queryKey: ['settings'], queryFn: () => api<Setting[]>('/settings') });
  const planSetting = settings.data?.find((item) => item.key === 'plans');
  const data = overview.data;
  const revenue = data ? Object.values(data.revenue_this_month_inr).reduce((sum, value) => sum + value, 0) : undefined;

  return (
    <>
      <PageHead
        subtitle="Live from the database. Test purchases are left out of revenue. Every change is in the activity log."
        title="Plans & payments"
      />
      <ErrorNote error={overview.error} />
      <div className="grid-4">
        <Stat label="Paying students" value={data ? Object.values(data.paying).reduce((sum, value) => sum + value, 0) : undefined} sub={data ? `${data.paying.chanakya} Chanakya · ${data.paying.mun} MUN · ${data.paying.bundle} both` : undefined} />
        <Stat label="Free trials running" value={data?.trials} />
        <Stat label="School and promo plans" value={data ? data.school + data.promo : undefined} sub={data ? `${data.school} school · ${data.promo} promo` : undefined} />
        <Stat label="Revenue this month" value={revenue === undefined ? undefined : rupees(revenue)} sub={data ? `${data.purchases_this_month} payments` : undefined} />
      </div>
      {data ? (
        <div className="card">
          <p className="muted" style={{ margin: 0 }}>
            Launch offer: {data.launch_offer_active ? `on until ${data.launch_offer_ends}` : 'over'} · Google Play payments:{' '}
            {data.play_configured ? 'on' : 'not set up yet (RevenueCat keys)'} · Web and parent payments: {data.web_configured ? 'on' : 'not set up yet (Razorpay keys)'}.
            {!data.play_configured && !data.web_configured ? ' Until then the app shows “Payments coming soon”.' : ''}
          </p>
        </div>
      ) : null}

      {planSetting ? <SettingCard key={`${planSetting.key}-${planSetting.updated_at}`} setting={planSetting} /> : null}

      {can.editSettings ? (
        <div className="grid-2">
          <GrantForm />
          <CreditsForm />
        </div>
      ) : null}

      <EntitlementsTable />
      <PurchasesTable />
    </>
  );
}

function Stat({ label, value, sub }: { label: string; value: number | string | undefined; sub?: string }) {
  return (
    <div className="card">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value ?? '—'}</div>
      {sub ? <div className="muted" style={{ fontSize: 13, marginTop: 4 }}>{sub}</div> : null}
    </div>
  );
}

function GrantForm() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [email, setEmail] = useState('');
  const [plan, setPlan] = useState('bundle');
  const [source, setSource] = useState('school');
  const [endsOn, setEndsOn] = useState('');
  const [note, setNote] = useState('');
  const grant = useMutation({
    mutationFn: () =>
      api<EntitlementRow>('/plans/grants', { method: 'POST', body: { email, plan, source, ends_on: endsOn || null, note: note || null } }),
    onSuccess: (row) => {
      toast(`${PLAN_LABELS[row.plan]} given to ${row.student}.`);
      setEmail('');
      setNote('');
      void queryClient.invalidateQueries({ queryKey: ['plans'] });
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    grant.mutate();
  };
  return (
    <form className="card" onSubmit={submit}>
      <div className="card-head">
        <h2>Give a plan</h2>
      </div>
      <p className="muted">A school seat or a promo. It works at once, on every device.</p>
      <ErrorNote error={grant.error} />
      <TextField label="Student’s email" onChange={setEmail} required value={email} />
      <div className="row-2">
        <SelectField
          label="Plan"
          onChange={setPlan}
          options={Object.entries(PLAN_LABELS).map(([value, label]) => ({ value, label }))}
          value={plan}
        />
        <SelectField
          label="Type"
          onChange={setSource}
          options={[
            { value: 'school', label: 'School' },
            { value: 'promo', label: 'Promo' },
          ]}
          value={source}
        />
      </div>
      <TextField hint="YYYY-MM-DD. Empty: until you end it." label="Last day" onChange={setEndsOn} placeholder="2027-03-31" value={endsOn} />
      <TextField label="Note (optional)" maxLength={300} onChange={setNote} value={note} />
      <div className="card-foot">
        <button className="btn btn-primary" disabled={!email || grant.isPending} type="submit">
          {grant.isPending ? 'Saving…' : 'Give plan'}
        </button>
      </div>
    </form>
  );
}

function CreditsForm() {
  const toast = useToast();
  const [email, setEmail] = useState('');
  const [kind, setKind] = useState('mun_session');
  const [quantity, setQuantity] = useState<number | null>(3);
  const add = useMutation({
    mutationFn: () => api<{ credits: Record<string, number> }>('/plans/credits', { method: 'POST', body: { email, kind, quantity } }),
    onSuccess: (result) => {
      toast(`Added. They now have ${result.credits.mun_session ?? 0} MUN sessions and ${result.credits.pro_feedback ?? 0} Pro feedbacks.`);
      setEmail('');
    },
  });
  return (
    <form
      className="card"
      onSubmit={(event) => {
        event.preventDefault();
        add.mutate();
      }}
    >
      <div className="card-head">
        <h2>Add pack credits</h2>
      </div>
      <p className="muted">Extra MUN sessions or Pro feedbacks, e.g. to make up for a problem or as a prize.</p>
      <ErrorNote error={add.error} />
      <TextField label="Student’s email" onChange={setEmail} required value={email} />
      <div className="row-2">
        <SelectField
          label="Credits"
          onChange={setKind}
          options={[
            { value: 'mun_session', label: 'MUN sessions' },
            { value: 'pro_feedback', label: 'Pro debate feedbacks' },
          ]}
          value={kind}
        />
        <NumberField label="How many" max={50} min={1} onChange={setQuantity} value={quantity} />
      </div>
      <div className="card-foot">
        <button className="btn btn-primary" disabled={!email || !quantity || add.isPending} type="submit">
          {add.isPending ? 'Adding…' : 'Add credits'}
        </button>
      </div>
    </form>
  );
}

function EntitlementsTable() {
  const can = useCan();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [q, setQ] = useState('');
  const [offset, setOffset] = useState(0);
  const search = useDebounced(q);
  const rows = useQuery({
    queryKey: ['plans', 'entitlements', search, offset],
    queryFn: () => api<Page<EntitlementRow>>(`/plans/entitlements${query({ q: search, limit: LIMIT, offset })}`),
    placeholderData: keepPreviousData,
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api<EntitlementRow>(`/plans/entitlements/${id}/revoke`, { method: 'POST' }),
    onSuccess: (row) => {
      toast(`Ended ${row.student}’s ${PLAN_LABELS[row.plan]}.`);
      void queryClient.invalidateQueries({ queryKey: ['plans'] });
    },
  });
  return (
    <div className="card table-card">
      <div className="card-head">
        <h2>Plans</h2>
      </div>
      <div className="toolbar">
        <SearchInput
          onChange={(value) => {
            setQ(value);
            setOffset(0);
          }}
          placeholder="Search name or email"
          value={q}
        />
      </div>
      <ErrorNote error={rows.error ?? revoke.error} />
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Student</th>
              <th>Plan</th>
              <th>Status</th>
              <th className="hide-sm">From</th>
              <th>Renews / ends</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rows.data?.items.map((row) => (
              <tr key={row.id}>
                <td>
                  <div className="title">{row.student}</div>
                  <div className="sub">{row.email}</div>
                </td>
                <td>{PLAN_LABELS[row.plan] ?? row.plan}</td>
                <td>
                  <span className={`status ${row.live ? 'status-published' : 'status-archived'}`}>{STATUS_LABELS[row.status] ?? row.status}</span>
                  {row.status === 'trialing' && row.trial_ends_at ? <div className="sub">Trial ends {formatDate(row.trial_ends_at)}</div> : null}
                </td>
                <td className="hide-sm">
                  {SOURCE_LABELS[row.source] ?? row.source}
                  {row.note ? <div className="sub">{row.note}</div> : null}
                </td>
                <td>{row.renews_at ? formatDate(row.renews_at) : 'No end date'}</td>
                <td>
                  {can.editSettings && row.live && (row.source === 'school' || row.source === 'promo') ? (
                    <button
                      className="btn btn-ghost btn-sm"
                      disabled={revoke.isPending}
                      onClick={() => window.confirm(`End ${row.student}’s ${PLAN_LABELS[row.plan]} now?`) && revoke.mutate(row.id)}
                      type="button"
                    >
                      End now
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.isPending ? <Empty>Loading…</Empty> : !rows.data?.items.length ? <Empty>No plans yet.</Empty> : null}
      {rows.data ? <Pager limit={LIMIT} offset={offset} onChange={setOffset} total={rows.data.total} /> : null}
    </div>
  );
}

function PurchasesTable() {
  const [offset, setOffset] = useState(0);
  const rows = useQuery({
    queryKey: ['plans', 'purchases', offset],
    queryFn: () => api<Page<PurchaseRow>>(`/plans/purchases${query({ limit: LIMIT, offset })}`),
    placeholderData: keepPreviousData,
  });
  return (
    <div className="card table-card">
      <div className="card-head">
        <h2>Purchases</h2>
      </div>
      <ErrorNote error={rows.error} />
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>When</th>
              <th>Student</th>
              <th>What</th>
              <th>Status</th>
              <th className="num">Amount</th>
            </tr>
          </thead>
          <tbody>
            {rows.data?.items.map((row) => (
              <tr key={row.id}>
                <td>{formatDate(row.created_at)}</td>
                <td>{row.student}</td>
                <td>
                  <div className="title">{row.product}</div>
                  <div className="sub">
                    {SOURCE_LABELS[row.provider] ?? (row.provider === 'razorpay' ? 'Razorpay' : row.provider)}
                    {row.paid_by_parent ? ' · parent' : ''}
                    {row.test ? ' · test' : ''}
                  </div>
                </td>
                <td>{PURCHASE_LABELS[row.status] ?? row.status}</td>
                <td className="num">{row.amount_inr ? rupees(row.amount_inr) : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.isPending ? <Empty>Loading…</Empty> : !rows.data?.items.length ? <Empty>No purchases yet.</Empty> : null}
      {rows.data ? <Pager limit={LIMIT} offset={offset} onChange={setOffset} total={rows.data.total} /> : null}
    </div>
  );
}
