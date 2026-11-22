import { useQuery } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { api, query } from '../api';
import { Chips, Empty, ErrorNote, PageHead, SelectField } from '../ui';
import { exportUrl, PeopleTable, signed, SOURCE_LABELS, STATUS_LABELS, type InviteStatus } from './People';

/** Founder C13: read live from the database; test users are never counted. */

type Users = {
  total: number;
  by_status: Record<InviteStatus, number>;
  invitable_now: number;
  email_needed: number;
  no_contact: number;
  in_two_plus_muns: number;
  new_active_per_day: { day: string; count: number }[];
};
type Practice = {
  debates_live: number;
  debates_vs_ai: number;
  reports_by_source: Record<string, number>;
  reports_total: number;
  average_improvement: number | null;
  students_improving: number;
  practice_minutes: number;
};
type LabelCount = { label: string; count: number };
type Sources = { by_school: LabelCount[]; by_mun: LabelCount[]; by_grade: LabelCount[]; by_committee: LabelCount[] };
type Board = 'mun' | 'debates' | 'improvement';
type Leaderboard = { board: Board; leaders: { rank: number; key: string; name: string; school: string; value: number }[]; schools: string[] };
type Money = {
  set_up: boolean;
  missing: string[];
  paying_by_plan: Record<string, number>;
  trials_running: number;
  revenue_this_month_inr: Record<string, number>;
  revenue_total_this_month_inr: number;
  event_registrations_this_month: number;
  event_fees_this_month_inr: number;
  ai: { cost_this_month_usd: number; active_users_this_month: number; cost_per_active_user_usd: number | null };
};

const PROVIDER_LABELS: Record<string, string> = { play: 'Google Play', apple: 'App Store', razorpay: 'Razorpay (web)' };
const BOARD_LABELS: Record<Board, string> = { mun: 'MUN experience', debates: 'Debates done', improvement: 'Improvement' };
const rupees = (value: number) => `₹${value.toLocaleString('en-IN', { maximumFractionDigits: 0 })}`;

function useSection<T>(name: string, path: string) {
  return useQuery({ queryKey: ['dashboard', name, path], queryFn: () => api<T>(path), refetchInterval: 60_000 });
}

export function Founder() {
  const users = useSection<Users>('users', '/dashboard/users');
  const practice = useSection<Practice>('practice', '/dashboard/practice');
  const sources = useSection<Sources>('sources', '/dashboard/sources');
  const money = useSection<Money>('money', '/dashboard/money');

  return (
    <>
      <PageHead subtitle="Live from the database. Test users are never counted. Every table downloads as CSV." title="Founder dashboard" />
      <ErrorNote error={users.error ?? practice.error ?? sources.error ?? money.error} />

      <Section csv={[['users_by_status', 'By status'], ['new_active_per_day', 'New active per day']]} title="1. Users">
        <div className="grid-4">
          <Stat label="Total profiles" value={users.data?.total} />
          <Stat label="Can be invited now" sub={users.data ? `${users.data.email_needed} need an email · ${users.data.no_contact} no contact` : undefined} value={users.data?.invitable_now} />
          <Stat label="In 2+ MUNs" value={users.data?.in_two_plus_muns} />
          <Stat label="Active" value={users.data?.by_status.active} />
        </div>
        <div className="grid-2">
          <div className="card">
            <div className="card-head">
              <h3>By status</h3>
            </div>
            <table>
              <tbody>
                {(Object.keys(STATUS_LABELS) as InviteStatus[]).map((status) => (
                  <tr key={status}>
                    <td>{STATUS_LABELS[status]}</td>
                    <td className="num">{users.data?.by_status[status] ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="card">
            <div className="card-head">
              <h3>New active users, last 30 days</h3>
            </div>
            {!users.data?.new_active_per_day.length ? (
              <Empty>No new active users in the last 30 days.</Empty>
            ) : (
              <table>
                <tbody>
                  {[...users.data.new_active_per_day].reverse().map((item) => (
                    <tr key={item.day}>
                      <td>{new Date(item.day).toLocaleDateString(undefined, { dateStyle: 'medium' })}</td>
                      <td className="num">{item.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      </Section>

      <Section csv={[['practice', 'Practice'], ['reports_by_source', 'Feedback by source']]} title="2. Practice activity">
        <div className="grid-4">
          <Stat label="Debates done" sub={practice.data ? `${practice.data.debates_live} live · ${practice.data.debates_vs_ai} vs AI` : undefined} value={practice.data ? practice.data.debates_live + practice.data.debates_vs_ai : undefined} />
          <Stat label="Feedback reports" value={practice.data?.reports_total} />
          <Stat
            label="Average improvement"
            sub={practice.data ? `points, over ${practice.data.students_improving} students with 2+ tries on a skill` : undefined}
            value={practice.data ? signed(practice.data.average_improvement) : undefined}
          />
          <Stat label="Practice minutes" value={practice.data?.practice_minutes.toLocaleString('en-IN')} />
        </div>
        <div className="card">
          <div className="card-head">
            <h3>Feedback reports by section</h3>
          </div>
          <table>
            <tbody>
              {Object.entries(practice.data?.reports_by_source ?? {}).map(([source, count]) => (
                <tr key={source}>
                  <td>{SOURCE_LABELS[source] ?? source}</td>
                  <td className="num">{count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Section>

      <Section
        csv={[
          ['schools', 'Schools'],
          ['muns', 'MUNs'],
          ['grades', 'Grades'],
          ['committees', 'Committees'],
        ]}
        title="3. Where students come from"
      >
        <div className="grid-2">
          <Counts empty="No schools yet." items={sources.data?.by_school} title="By school" />
          <Counts empty="No SYM MUN history yet." items={sources.data?.by_mun} title="By MUN" />
          <Counts empty="No grades yet." items={sources.data?.by_grade} title="By grade" />
          <Counts empty="No Single Player MUN sessions yet." items={sources.data?.by_committee} title="By committee practised" />
        </div>
      </Section>

      <LeaderboardSection />

      <Section title="5. Students">
        <PeopleTable />
      </Section>

      <Section csv={[['money', 'Money']]} title="6. Money">
        {money.data && !money.data.set_up ? (
          <div className="alert alert-error" role="status">
            Plans and payments aren’t set up yet ({money.data.missing.join(', ')}). These numbers stay at zero until they are.
          </div>
        ) : null}
        <div className="grid-4">
          <Stat
            label="Paying users"
            sub={money.data ? Object.entries(money.data.paying_by_plan).map(([plan, count]) => `${plan} ${count}`).join(' · ') || 'none yet' : undefined}
            value={money.data ? Object.values(money.data.paying_by_plan).reduce((a, b) => a + b, 0) : undefined}
          />
          <Stat label="Trials running" value={money.data?.trials_running} />
          <Stat
            label="Revenue this month"
            sub={money.data ? Object.entries(money.data.revenue_this_month_inr).map(([name, value]) => `${PROVIDER_LABELS[name] ?? name} ${rupees(value)}`).join(' · ') : undefined}
            value={money.data ? rupees(money.data.revenue_total_this_month_inr) : undefined}
          />
          <Stat label="Event registrations" sub={money.data ? `${rupees(money.data.event_fees_this_month_inr)} in fees this month` : undefined} value={money.data?.event_registrations_this_month} />
        </div>
        <div className="grid-4">
          <Stat label="AI cost this month" value={money.data ? `$${money.data.ai.cost_this_month_usd.toFixed(2)}` : undefined} />
          <Stat
            label="AI cost per active user"
            sub={money.data ? `${money.data.ai.active_users_this_month} active this month` : undefined}
            value={money.data ? (money.data.ai.cost_per_active_user_usd === null ? '—' : `$${money.data.ai.cost_per_active_user_usd.toFixed(3)}`) : undefined}
          />
        </div>
      </Section>
    </>
  );
}

function LeaderboardSection() {
  const [board, setBoard] = useState<Board>('mun');
  const [school, setSchool] = useState('');
  const leaders = useSection<Leaderboard>(`leaderboard-${board}-${school}`, `/dashboard/leaderboard${query({ board, school })}`);
  return (
    <Section csvHref={exportUrl({ table: 'leaderboard', board, school })} title="4. Leaderboard">
      <div className="toolbar">
        <Chips<Board> label="Leaderboard" onChange={setBoard} options={(Object.keys(BOARD_LABELS) as Board[]).map((value) => ({ value, label: BOARD_LABELS[value] }))} value={board} />
        <SelectField
          label="School"
          onChange={setSchool}
          options={[{ value: '', label: 'All schools' }, ...(leaders.data?.schools ?? []).map((name) => ({ value: name, label: name }))]}
          value={school}
        />
      </div>
      <div className="card table-card">
        {!leaders.data?.leaders.length ? (
          <Empty>{leaders.isPending ? 'Loading…' : 'Nobody on this board yet.'}</Empty>
        ) : (
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>Student</th>
                <th className="hide-sm">School</th>
                <th className="num">{BOARD_LABELS[board]}</th>
              </tr>
            </thead>
            <tbody>
              {leaders.data.leaders.map((item) => (
                <tr key={item.key}>
                  <td>{item.rank}</td>
                  <td>{item.name}</td>
                  <td className="hide-sm">{item.school || '—'}</td>
                  <td className="num">{board === 'improvement' ? signed(item.value) : item.value}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </Section>
  );
}

function Section({ title, csv, csvHref, children }: { title: string; csv?: [string, string][]; csvHref?: string; children: ReactNode }) {
  return (
    <section style={{ display: 'grid', gap: 16, marginBottom: 32 }}>
      <div className="card-head">
        <h2>{title}</h2>
        <div className="toolbar">
          {csv?.map(([table, label]) => (
            <a className="btn btn-ghost btn-sm" href={exportUrl({ table })} key={table}>
              CSV: {label}
            </a>
          ))}
          {csvHref ? (
            <a className="btn btn-ghost btn-sm" href={csvHref}>
              Download CSV
            </a>
          ) : null}
        </div>
      </div>
      {children}
    </section>
  );
}

function Counts({ title, items, empty }: { title: string; items: LabelCount[] | undefined; empty: string }) {
  return (
    <div className="card">
      <div className="card-head">
        <h3>{title}</h3>
      </div>
      {!items?.length ? (
        <Empty>{empty}</Empty>
      ) : (
        <div className="table-wrap" style={{ maxHeight: 320, overflowY: 'auto' }}>
          <table>
            <tbody>
              {items.map((item) => (
                <tr key={item.label}>
                  <td>{item.label}</td>
                  <td className="num">{item.count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Stat({ label, value, sub }: { label: string; value: number | string | undefined; sub?: string }) {
  return (
    <div className="card">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value ?? '—'}</div>
      {sub ? <div className="muted" style={{ fontSize: 13 }}>{sub}</div> : null}
    </div>
  );
}
