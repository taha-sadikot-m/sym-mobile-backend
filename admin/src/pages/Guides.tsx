import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import { api, GUIDE_KIND_LABELS, uploadWith, type Guide, type GuideDetail, type GuideKind } from '../api';
import {
  Chips,
  Drawer,
  Empty,
  ErrorNote,
  ListEditor,
  NumberField,
  PageHead,
  SearchInput,
  SelectField,
  TextArea,
  TextField,
  Toggle,
  formatDate,
  useCan,
  useToast,
} from '../ui';

const GUIDES_KEY = ['guides'] as const;
type KindFilter = 'all' | GuideKind;

/**
 * The study-guide library (founder C10): what caucus topics, POIs and research packs are written from.
 * Conference guides are reference-only unless their licence allows: students see the title and link, never the text.
 */
export function Guides() {
  const can = useCan();
  const guides = useQuery({ queryKey: GUIDES_KEY, queryFn: () => api<Guide[]>('/guides') });
  const [q, setQ] = useState('');
  const [kind, setKind] = useState<KindFilter>('all');
  const [editing, setEditing] = useState<Guide | 'new' | null>(null);

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (guides.data ?? []).filter(
      (item) =>
        (kind === 'all' || item.kind === kind) &&
        (!needle || `${item.title} ${item.agenda} ${item.committee} ${item.conference} ${item.tags.join(' ')}`.toLowerCase().includes(needle)),
    );
  }, [guides.data, q, kind]);

  return (
    <>
      <PageHead
        actions={
          can.editContent ? (
            <button className="btn btn-primary" onClick={() => setEditing('new')} type="button">
              Add a guide
            </button>
          ) : null
        }
        subtitle="Study guides and UN documents that caucus topics, Points of Information and research packs are written from. Students see each source's title and link."
        title="Study guides"
      />
      <div className="toolbar">
        <SearchInput onChange={setQ} placeholder="Search title, agenda, committee or tag" value={q} />
      </div>
      <Chips<KindFilter>
        label="Filter by kind"
        onChange={setKind}
        options={[
          { value: 'all', label: 'All', count: guides.data?.length },
          ...Object.entries(GUIDE_KIND_LABELS).map(([value, label]) => ({
            value: value as GuideKind,
            label,
            count: guides.data?.filter((item) => item.kind === value).length,
          })),
        ]}
        value={kind}
      />
      <ErrorNote error={guides.error} />
      <div className="card table-card">
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Guide</th>
                <th className="hide-sm">Committee</th>
                <th className="hide-sm">Search</th>
                <th>Students see</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((item) => (
                <tr className="clickable" key={item.id} onClick={() => setEditing(item)}>
                  <td>
                    <div className="title">{item.title}</div>
                    <div className="sub">
                      {GUIDE_KIND_LABELS[item.kind]}
                      {item.agenda ? ` · ${item.agenda}` : ''}
                      {item.year ? ` · ${item.year}` : ''}
                    </div>
                  </td>
                  <td className="hide-sm">{item.committee || '—'}</td>
                  <td className="hide-sm">
                    {item.embedded}/{item.sections} sections
                  </td>
                  <td>{item.can_show_text ? 'Text and link' : 'Title and link only'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {guides.isPending ? <Empty>Loading…</Empty> : !rows.length ? <Empty>No guides match.</Empty> : null}
      </div>
      {editing ? <GuideDrawer guide={editing === 'new' ? null : editing} onClose={() => setEditing(null)} /> : null}
    </>
  );
}

type Form = {
  title: string;
  kind: GuideKind;
  source_url: string;
  conference: string;
  committee: string;
  committee_slug: string;
  agenda: string;
  year: number | null;
  licence: string;
  can_show_text: boolean;
  tags: string[];
  excerpt: string;
};

const EMPTY: Form = {
  title: '',
  kind: 'conference',
  source_url: '',
  conference: '',
  committee: '',
  committee_slug: '',
  agenda: '',
  year: null,
  licence: '',
  can_show_text: false,
  tags: [],
  excerpt: '',
};

type Source = 'pdf' | 'text' | 'link';

function GuideDrawer({ guide, onClose }: { guide: Guide | null; onClose: () => void }) {
  const can = useCan();
  const toast = useToast();
  const queryClient = useQueryClient();
  const readOnly = !can.editContent;
  const [form, setForm] = useState<Form>(
    guide
      ? { ...EMPTY, ...guide, source_url: guide.source_url ?? '', committee_slug: guide.committee_slug ?? '' }
      : EMPTY,
  );
  const [source, setSource] = useState<Source>('pdf');
  const [file, setFile] = useState<File | null>(null);
  const [text, setText] = useState('');
  const detail = useQuery({
    queryKey: ['guide', guide?.id],
    queryFn: () => api<GuideDetail>(`/guides/${guide?.id}`),
    enabled: !!guide,
  });
  const set = <K extends keyof Form>(key: K) => (value: Form[K]) => setForm((current) => ({ ...current, [key]: value }));
  const setKind = (value: GuideKind) =>
    // SYM guides and UN documents may be shown; conference guides are reference-only unless the licence allows.
    setForm((current) => ({ ...current, kind: value, can_show_text: value !== 'conference' }));
  const done = async (message: string) => {
    await queryClient.invalidateQueries({ queryKey: GUIDES_KEY });
    toast(message);
    onClose();
  };
  const fields = {
    ...form,
    source_url: form.source_url.trim() || null,
    committee_slug: form.committee_slug.trim() || null,
    tags: form.tags.map((item) => item.trim()).filter(Boolean),
  };
  const save = useMutation({
    mutationFn: async () => {
      if (guide) return api<Guide>(`/guides/${guide.id}`, { method: 'PATCH', body: fields });
      if (source === 'pdf' && file) return uploadWith<Guide>('/guides/upload', file, { meta: JSON.stringify(fields) });
      return api<Guide>('/guides', { method: 'POST', body: { ...fields, text: source === 'text' ? text : '' } });
    },
    onSuccess: (saved) =>
      done(
        guide
          ? 'Guide saved.'
          : `Guide added: ${saved.sections} sections${saved.embedded < saved.sections ? ' (search embeddings pending — use “Embed now”)' : ''}.`,
      ),
  });
  const embed = useMutation({
    mutationFn: () => api<{ embedded: number; missing: number }>(`/guides/${guide?.id}/embed`, { method: 'POST' }),
    onSuccess: async (result) => {
      await queryClient.invalidateQueries({ queryKey: GUIDES_KEY });
      await queryClient.invalidateQueries({ queryKey: ['guide', guide?.id] });
      toast(result.missing ? `Embedded ${result.embedded}; ${result.missing} still waiting (is the Gemini key set?).` : `Embedded ${result.embedded} sections.`);
    },
  });
  const remove = useMutation({
    mutationFn: () => api(`/guides/${guide?.id}`, { method: 'DELETE' }),
    onSuccess: () => done('Guide removed.'),
  });
  const missingContent =
    !guide && (source === 'pdf' ? !file : source === 'text' ? text.trim().length < 80 : form.excerpt.trim().length < 20 || !form.source_url.trim());
  const canSave = form.title.trim().length >= 3 && !missingContent;

  return (
    <Drawer
      footer={
        readOnly ? (
          <span className="muted">Your role can view guides but not change them.</span>
        ) : (
          <>
            {guide ? (
              <button
                className="btn btn-danger"
                disabled={remove.isPending}
                onClick={() => window.confirm('Remove this guide from the library?') && remove.mutate()}
                type="button"
              >
                Remove
              </button>
            ) : null}
            {guide && guide.embedded < guide.sections ? (
              <button className="btn btn-ghost" disabled={embed.isPending} onClick={() => embed.mutate()} type="button">
                {embed.isPending ? 'Embedding…' : 'Embed now'}
              </button>
            ) : null}
            <span className="spacer" />
            <button className="btn btn-ghost" onClick={onClose} type="button">
              Cancel
            </button>
            <button className="btn btn-primary" disabled={save.isPending || !canSave} onClick={() => save.mutate()} type="button">
              {save.isPending ? 'Saving…' : guide ? 'Save changes' : 'Add guide'}
            </button>
          </>
        )
      }
      onClose={onClose}
      title={guide ? 'Edit guide' : 'Add a guide'}
    >
      <ErrorNote error={save.error ?? remove.error ?? embed.error} />
      <TextField disabled={readOnly} label="Title" maxLength={300} onChange={set('title')} value={form.title} />
      <div className="row-2">
        <SelectField
          disabled={readOnly}
          label="Kind"
          onChange={(value) => setKind(value as GuideKind)}
          options={Object.entries(GUIDE_KIND_LABELS).map(([value, label]) => ({ value, label }))}
          value={form.kind}
        />
        <NumberField disabled={readOnly} label="Year" max={2100} min={1945} onChange={set('year')} value={form.year} />
      </div>
      <TextField
        disabled={readOnly}
        hint="Students get this link. Required for a web source."
        label="Link to the original"
        maxLength={1000}
        onChange={set('source_url')}
        placeholder="https://"
        value={form.source_url}
      />
      <div className="row-2">
        <TextField disabled={readOnly} label="Committee" maxLength={160} onChange={set('committee')} placeholder="UN General Assembly" value={form.committee} />
        <TextField
          disabled={readOnly}
          hint="The catalogue's id, e.g. unga, unsc, unhrc"
          label="Committee id"
          maxLength={64}
          onChange={set('committee_slug')}
          value={form.committee_slug}
        />
      </div>
      <TextField disabled={readOnly} label="Agenda" maxLength={300} onChange={set('agenda')} value={form.agenda} />
      <div className="row-2">
        <TextField disabled={readOnly} label="Conference or publisher" maxLength={200} onChange={set('conference')} value={form.conference} />
        <TextField disabled={readOnly} label="Licence" maxLength={200} onChange={set('licence')} placeholder="e.g. CC BY 4.0, or all rights reserved" value={form.licence} />
      </div>
      <Toggle
        checked={form.can_show_text}
        disabled={readOnly}
        hint="Only for SYM's own guides, UN documents, or a licence that allows it. Otherwise students see the title and link only."
        label="Students may read its text"
        onChange={set('can_show_text')}
      />
      <ListEditor disabled={readOnly} items={form.tags} label="Tags" max={20} onChange={set('tags')} placeholder="e.g. climate, refugees" />
      <TextArea disabled={readOnly} label="Excerpt or summary" maxLength={4000} onChange={set('excerpt')} rows={3} value={form.excerpt} />

      {!guide && !readOnly ? (
        <>
          <Chips<Source>
            label="Where the text comes from"
            onChange={setSource}
            options={[
              { value: 'pdf', label: 'Upload a PDF' },
              { value: 'text', label: 'Paste the text' },
              { value: 'link', label: 'Link + excerpt only' },
            ]}
            value={source}
          />
          {source === 'pdf' ? (
            <label className="upload">
              <strong>{file ? file.name : 'Choose a PDF'}</strong>
              <span className="muted">Up to 20 MB, with selectable text (not a scan)</span>
              <input accept="application/pdf,.pdf" onChange={(event) => setFile(event.target.files?.[0] ?? null)} type="file" />
            </label>
          ) : null}
          {source === 'text' ? <TextArea label="The guide's text" onChange={setText} rows={10} value={text} /> : null}
          {source === 'link' ? <p className="muted">The excerpt above is stored and searched; nothing else is copied from the page.</p> : null}
        </>
      ) : null}

      {guide ? (
        <>
          <div className="field-label">
            Sections ({guide.embedded}/{guide.sections} embedded for search) · added {formatDate(guide.created_at)}
            {guide.file_name ? ` · ${guide.file_name}` : ''}
          </div>
          <ErrorNote error={detail.error} />
          {detail.data?.section_list.slice(0, 30).map((section) => (
            <div className="card" key={section.id} style={{ padding: 12, marginBottom: 8 }}>
              <strong>{section.heading || `Section ${section.position + 1}`}</strong>
              {section.embedded ? null : <span className="muted"> · not embedded yet</span>}
              <p className="muted" style={{ margin: '4px 0 0' }}>
                {section.text}
              </p>
            </div>
          ))}
        </>
      ) : null}
    </Drawer>
  );
}
