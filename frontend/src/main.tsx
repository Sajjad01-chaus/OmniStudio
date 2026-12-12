import { cloneElement, useEffect, useId, useState } from 'react';
import type { FormEvent, ReactElement } from 'react';
import { createRoot } from 'react-dom/client';
import { ApiError, messageFor, request, uploadAttachment } from './api';
import type { Brief, Content, Dashboard, Decision, DemoConfig, Job, JobDetail, MediaAttachment, Platform, Post } from './types';
import './styles.css';

const emptyBrief: Brief = { business: '', details: '', topic: '', audience: '', tone: '', facts: [] };
const sample: Brief = {
  business: 'Common Ground Coffee',
  details: 'An independent neighborhood coffee shop with a takeaway counter.',
  topic: 'A slower start to Saturday',
  audience: 'Local coffee drinkers and weekend visitors',
  tone: 'Warm, relaxed, conversational',
  facts: ['Open Saturdays from 8 AM to 4 PM.', 'Serves espresso and oat milk drinks.', 'Located at 12 Market Lane.'],
};
const platforms: Platform[] = ['facebook', 'instagram'];
const platformName: Record<Platform, string> = { facebook: 'Facebook', instagram: 'Instagram' };

const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
const formatDate = (date: string) => dateFormat.format(new Date(date));

function Badge({ status }: { status: string }) {
  return <span className={'badge badge-' + status}>{status}</span>;
}

function Field({ label, children, hint }: {
  label: string; children: ReactElement<{ id?: string; 'aria-describedby'?: string }>; hint?: string;
}) {
  const id = useId();
  const hintId = hint ? id + '-hint' : undefined;
  return <div className="field"><label htmlFor={id}>{label}</label>
    {cloneElement(children, { id, 'aria-describedby': hintId })}
    {hint && <small id={hintId}>{hint}</small>}
  </div>;
}

function BriefForm({ onSave, busy }: { onSave: (brief: Brief) => void; busy: boolean }) {
  const [brief, setBrief] = useState(emptyBrief);
  const [facts, setFacts] = useState('');
  const change = (field: keyof Omit<Brief, 'facts'>, value: string) =>
    setBrief((current) => ({ ...current, [field]: value }));
  function submit(event: FormEvent) {
    event.preventDefault();
    onSave({ ...brief, facts: facts.split('\n').map((fact) => fact.trim()).filter(Boolean) });
  }
  return (
    <section className="panel">
      <div className="panel-heading"><h2>Content brief</h2><button type="button" className="text-button" onClick={() => { setBrief(sample); setFacts(sample.facts.join('\n')); }}>Use example</button></div>
      <form className="fields" onSubmit={submit}>
        <div className="form-grid">
          <Field label="Business name"><input required maxLength={140} value={brief.business} onChange={(event) => change('business', event.target.value)} placeholder="Common Ground Coffee" /></Field>
          <Field label="Post topic"><input required maxLength={280} value={brief.topic} onChange={(event) => change('topic', event.target.value)} placeholder="What are you posting about?" /></Field>
        </div>
        <Field label="Business details"><textarea rows={3} required maxLength={2000} value={brief.details} onChange={(event) => change('details', event.target.value)} placeholder="What does the business do?" /></Field>
        <div className="form-grid">
          <Field label="Target audience"><input required maxLength={280} value={brief.audience} onChange={(event) => change('audience', event.target.value)} placeholder="Who is this post for?" /></Field>
          <Field label="Preferred tone"><input required maxLength={100} value={brief.tone} onChange={(event) => change('tone', event.target.value)} placeholder="Warm and conversational" /></Field>
        </div>
        <Field label="Facts the post can claim" hint="One fact per line. Include any prices, offers, hours, or credentials you want the post to use."><textarea rows={4} maxLength={4800} value={facts} onChange={(event) => setFacts(event.target.value)} placeholder="Open Saturdays from 8 AM to 4 PM." /></Field>
        <div className="actions"><button className="primary" disabled={busy}>{busy ? 'Saving…' : 'Save brief'}</button></div>
      </form>
    </section>
  );
}

type PostAction = (path: string, body: unknown, success: string) => void;

function MediaPreview({ media }: { media: MediaAttachment }) {
  const [failed, setFailed] = useState(false);
  const src = '/api/posts/' + media.post_id + '/media/' + media.id;
  return <figure className="media-preview">
    {failed ? <p role="status" className="notice">This file could not be played or displayed. Try another export.</p> :
      media.content_type.startsWith('video/') ?
        <video controls playsInline preload="metadata" src={src} aria-label={media.filename} onError={() => setFailed(true)} /> :
        <img src={src} alt={'Attachment preview for ' + media.filename} onError={() => setFailed(true)} />}
    <figcaption>{media.filename}</figcaption>
  </figure>;
}

function PostEditor({ post, config, busy, onAction, onJob }: {
  post: Post; config: DemoConfig; busy: boolean; onAction: PostAction; onJob: (id: string) => void;
}) {
  const revision = post.revision;
  const [caption, setCaption] = useState(revision?.content.caption ?? '');
  const [hashtags, setHashtags] = useState(revision?.content.hashtags.join(' ') ?? '');
  const [cta, setCta] = useState(revision?.content.cta ?? '');
  const [media, setMedia] = useState<MediaAttachment | null>(revision?.media ?? null);
  const [mediaError, setMediaError] = useState('');
  const [uploading, setUploading] = useState(false);
  const [reason, setReason] = useState('');
  const [selected, setSelected] = useState<Platform[]>([]);
  const [mode, setMode] = useState<'now' | 'schedule'>('now');
  const [date, setDate] = useState('');
  const [simulateFailure, setSimulateFailure] = useState(false);
  const content: Content = { caption, hashtags: hashtags.split(/[\s,]+/).filter(Boolean), cta };
  const textDirty = revision ? JSON.stringify(content) !== JSON.stringify(revision.content) : Boolean(caption || hashtags || cta);
  const dirty = textDirty || media?.id !== revision?.media?.id;
  const locked = post.jobs.length > 0;
  const working = busy || uploading;
  const canApprove = !dirty && revision?.validation_state === 'passed' && post.decision !== 'approved';
  const availablePlatforms = platforms.filter((platform) => !post.jobs.some((job) => job.platform === platform));
  const prefix = '/posts/' + post.id;
  const revisionInput = { expected_revision_id: revision?.id ?? null, media_id: media?.id ?? null };

  async function attach(file: File) {
    setMediaError('');
    if (file.size > config.media_max_bytes) {
      setMediaError('Choose a smaller attachment.');
      return;
    }
    setUploading(true);
    try {
      setMedia(await uploadAttachment(post.id, file));
    } catch (error) {
      setMediaError(messageFor(error));
    } finally {
      setUploading(false);
    }
  }

  function saveEdit(event: FormEvent) {
    event.preventDefault();
    if (!working) onAction(prefix + '/edit', { ...revisionInput, content }, 'Revision saved.');
  }

  function review(decision: Decision) {
    if (!revision) return;
    onAction(prefix + '/review', { revision_id: revision.id, decision, reason },
      decision === 'approved' ? 'Revision approved. Choose where to publish.' : 'Revision rejected.');
  }

  function publish(event: FormEvent) {
    event.preventDefault();
    if (!revision) return;
    const targets = selected.filter((platform) => availablePlatforms.includes(platform));
    onAction(prefix + '/publish', {
      revision_id: revision.id,
      platforms: targets,
      scheduled_for: mode === 'schedule' ? new Date(date).toISOString() : null,
      simulate_failure: simulateFailure,
    }, mode === 'schedule' ? 'Publishing scheduled.' : 'Publishing queued.');
    setSelected([]);
  }

  return (
    <div className="editor-layout">
      <div className="stack">
        <section className="panel">
          <div className="panel-heading">
            <div><h2>{revision ? 'Draft editor' : 'Write your first draft'}</h2>{revision && <p className="muted">Revision {revision.number}{revision.model ? ' · Generated with Groq' : ''}</p>}</div>
            <button type="button" className="secondary" disabled={working || locked || !config.live_ai_configured}
              onClick={() => onAction(prefix + '/generate', revisionInput, 'AI draft saved.')}>
              {busy ? 'Working…' : revision ? 'Regenerate' : 'Generate with AI'}
            </button>
          </div>
          {!config.live_ai_configured && <p className="notice">Set a Groq API key to enable generation and claim checks.</p>}
          <form className="fields" onSubmit={saveEdit}>
            <Field label="Caption"><textarea rows={7} required maxLength={2000} value={caption} disabled={locked} onChange={(event) => setCaption(event.target.value)} placeholder="Write a caption or generate a draft from the brief." /></Field>
            <Field label="Hashtags" hint="Separate hashtags with spaces."><input maxLength={731} value={hashtags} disabled={locked} onChange={(event) => setHashtags(event.target.value)} placeholder="#WeekendCoffee" /></Field>
            <Field label="Call to action"><input required maxLength={180} value={cta} disabled={locked} onChange={(event) => setCta(event.target.value)} placeholder="Stop by this Saturday." /></Field>
            {media && <MediaPreview key={media.id} media={media} />}
            {!locked && <>
              <Field label={media ? 'Replace attachment' : 'Attach an image or video'} hint={config.media_max_bytes ? 'JPEG, PNG, MP4, or WebM · Up to ' + Math.floor(config.media_max_bytes / 1024 ** 2) + ' MB' : undefined}>
                <input type="file" accept="image/jpeg,image/png,video/mp4,video/webm" disabled={working || !config.media_max_bytes} onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = '';
                  if (file) void attach(file);
                }} />
              </Field>
              {uploading && <p className="muted" role="status">Uploading attachment…</p>}
              {mediaError && <p className="error" role="alert">{mediaError}</p>}
              {media?.content_type.startsWith('image/') && config.image_suggestions_configured && <div className="image-suggestion">
                <button type="button" className="secondary" disabled={working} onClick={() => onAction(
                  prefix + '/suggest-from-image', revisionInput, 'Image-based draft saved. Review it before approving.',
                )}>Suggest from image</button>
                <p className="muted">Creates a new draft using a resized copy of your image sent to Groq.</p>
              </div>}
              <div className="actions">
                <button className="primary" disabled={working || (!dirty && revision?.validation_state !== 'unchecked')}>{dirty || !revision ? 'Save and check claims' : 'Run claim check again'}</button>
                {media && <button type="button" className="secondary" disabled={working} onClick={() => { setMedia(null); setMediaError(''); }}>Remove attachment</button>}
              </div>
            </>}
          </form>
        </section>
        <section className="panel">
          <div className="panel-heading"><h2>Approval</h2><Badge status={post.decision ?? 'draft'} /></div>
          {revision ? (
            <div className="fields">
              {revision.validation_state === 'passed' ? <p className="validation-pass">Claim check passed against the facts in your brief.</p> :
                <div className="notice" role="status"><strong>{revision.validation_state === 'blocked' ? 'Claims need attention' : 'Claim check incomplete'}</strong><ul>{revision.findings.map((finding) => <li key={finding}>{finding}</li>)}</ul></div>}
              {dirty && <p className="muted">Save your changes before reviewing the revision.</p>}
              {media && <p className="muted">Review the attachment before approving. The AI claim check covers the written copy.</p>}
              {!locked && <><Field label="Review note (optional)"><input value={reason} maxLength={500} onChange={(event) => setReason(event.target.value)} /></Field>
                <div className="actions">
                  <button type="button" className="primary" disabled={working || !canApprove} onClick={() => review('approved')}>Approve revision</button>
                  <button type="button" className="secondary" disabled={working || dirty || post.decision === 'rejected'} onClick={() => review('rejected')}>Reject</button>
                </div></>}
            </div>
          ) : <p className="muted">Save or generate a draft to start review.</p>}
          {post.history.length > 0 && <ol className="timeline">
            {post.history.map(({ revision: number, event }, index) => <li key={event.created_at + index}>
              <div><strong>Revision {number} {event.decision}</strong><small>{event.actor} · {formatDate(event.created_at)}</small>{event.reason && <p>{event.reason}</p>}</div>
            </li>)}
          </ol>}
        </section>
      </div>
      <aside className="stack">
        <section className="panel">
          <div className="panel-heading"><h2>Publishing</h2><span className="badge badge-draft">Mock</span></div>
          {post.jobs.length > 0 && <ul className="job-list">{post.jobs.map((job) => (
            <li key={job.id}><button type="button" className="job-row" onClick={() => onJob(job.id)}><span>{platformName[job.platform]} <small>Job details</small></span><Badge status={job.state} /></button></li>
          ))}</ul>}
          {post.decision === 'approved' && availablePlatforms.length > 0 ? <form className="fields" onSubmit={publish}>
            <fieldset><legend>Destinations</legend><div className="choice-list">{availablePlatforms.map((platform) => (
              <label key={platform}><input type="checkbox" checked={selected.includes(platform)} onChange={(event) => setSelected((current) => event.target.checked ? [...current, platform] : current.filter((item) => item !== platform))} /> {platformName[platform]}</label>
            ))}</div></fieldset>
            <Field label="Timing"><select value={mode} onChange={(event) => setMode(event.target.value === 'now' ? 'now' : 'schedule')}><option value="now">Publish now</option><option value="schedule">Schedule for later</option></select></Field>
            {mode === 'schedule' && <Field label="Local date and time" hint={timezone}><input type="datetime-local" required value={date} onChange={(event) => setDate(event.target.value)} /></Field>}
            {config.mock_failure_simulation && <label className="check-line"><input type="checkbox" checked={simulateFailure} onChange={(event) => setSimulateFailure(event.target.checked)} /> Simulate a first-attempt failure</label>}
            <button className="primary" disabled={working || dirty || !selected.some((platform) => availablePlatforms.includes(platform))}>{mode === 'now' ? 'Queue publishing' : 'Schedule publishing'}</button>
          </form> : !locked && <p className="muted">Approve the draft to choose destinations and a publish time.</p>}
        </section>
        <section className="panel brief-summary">
          <h2>Brief</h2>
          <p>{post.brief.details}</p>
          <dl><dt>Audience</dt><dd>{post.brief.audience}</dd><dt>Tone</dt><dd>{post.brief.tone}</dd></dl>
          {post.brief.facts.length > 0 && <><h3>Supplied facts</h3><ul>{post.brief.facts.map((fact, index) => <li key={index}>{fact}</li>)}</ul></>}
        </section>
      </aside>
    </div>
  );
}

function JobPanel({ id, onClose }: { id: string; onClose: () => void }) {
  const [job, setJob] = useState<JobDetail>();
  const [error, setError] = useState('');
  const [scheduleError, setScheduleError] = useState('');
  const [draft, setDraft] = useState<{ date: string; expected: string }>();
  const [saving, setSaving] = useState(false);
  const [rescheduled, setRescheduled] = useState(false);

  useEffect(() => {
    if (saving) return;
    let active = true;
    const update = () => {
      request<JobDetail>('/jobs/' + id).then((data) => {
        if (active) { setJob(data); setError(''); }
      }).catch((reason: unknown) => { if (active) setError(messageFor(reason)); });
    };
    update();
    const timer = window.setInterval(update, 3000);
    return () => { active = false; window.clearInterval(timer); };
  }, [id, saving]);

  async function reschedule(event: FormEvent) {
    event.preventDefault();
    if (!draft?.date) return;
    const next = new Date(draft.date);
    if (!Number.isFinite(next.getTime()) || next.getTime() <= Date.now()) {
      setScheduleError('Choose a date and time in the future.');
      return;
    }
    setSaving(true);
    setRescheduled(false);
    setScheduleError('');
    try {
      setJob(await request<JobDetail>('/jobs/' + id + '/schedule', 'PATCH', {
        expected_available_at: draft.expected,
        scheduled_for: next.toISOString(),
      }));
      setDraft(undefined);
      setRescheduled(true);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) setDraft(undefined);
      setScheduleError(messageFor(reason));
    } finally {
      setSaving(false);
    }
  }

  return <section className="panel job-detail" aria-labelledby="job-title">
    <div className="panel-heading"><h2 id="job-title">{job ? platformName[job.platform] + ' job' : 'Job details'}</h2><button className="text-button" type="button" onClick={onClose}>Close</button></div>
    {error && <p role="alert" className="error">{error}</p>}
    {job ? <>
      <div className="job-description"><Badge status={job.state} /><span>Mock provider</span><span>{job.attempt_count} {job.attempt_count === 1 ? 'attempt' : 'attempts'}</span></div>
      {job.published_at && <p>Published {formatDate(job.published_at)}</p>}
      {(job.state === 'scheduled' || job.state === 'queued') && <p>{job.attempt_count > 0 ? 'Next retry' : 'Available'} {formatDate(job.available_at)}</p>}
      {job.mock_reference && <p className="receipt">Receipt <code>{job.mock_reference}</code></p>}
      {job.media && <MediaPreview key={job.media.id} media={job.media} />}
      {job.state === 'scheduled' && <form className="schedule-form" onSubmit={reschedule}>
        <Field label="New publish time" hint={timezone}><input type="datetime-local" required value={draft?.date ?? ''} disabled={saving}
          onChange={(event) => setDraft({ date: event.target.value, expected: draft?.expected ?? job.available_at })} /></Field>
        <button className="secondary" disabled={saving || !draft?.date}>{saving ? 'Saving…' : 'Reschedule'}</button>
      </form>}
      {scheduleError && <p role="alert" className="error">{scheduleError}</p>}
      {rescheduled && <p role="status" className="success">Publish time updated.</p>}
      {!!job.schedule_changes.length && <ol className="timeline" aria-label="Schedule changes">
        {job.schedule_changes.map((change) => <li key={change.changed_at}>
          <strong>Publish time changed</strong>
          <small>{formatDate(change.previous_at)} → {formatDate(change.scheduled_at)}</small>
        </li>)}
      </ol>}
      {job.attempts.length > 0 && <ol className="timeline">{job.attempts.map((attempt) => <li key={attempt.number}><div>
        <strong>Attempt {attempt.number} · {(attempt.outcome ?? 'processing').replaceAll('_', ' ')}</strong>
        <small>{formatDate(attempt.started_at)}</small>
        {attempt.error_code && <p>{attempt.error_code.replaceAll('_', ' ')}</p>}
      </div></li>)}</ol>}
    </> : !error && <p>Loading job details…</p>}
  </section>;
}

function Overview({ dashboard, onOpen, onNew }: { dashboard: Dashboard; onOpen: (id: string) => void; onNew: () => void }) {
  const metrics = [
    ['Total posts', dashboard.total_posts],
    ['Scheduled posts', dashboard.scheduled_posts],
    ['Published posts', dashboard.published_posts],
    ['Failed jobs', dashboard.failed_jobs],
  ] as const;
  return <>
    <div className="metrics" aria-label="Publishing metrics">{metrics.map(([label, total]) => <div key={label}><span>{label}</span><strong>{total}</strong></div>)}</div>
    <section className="panel posts-panel">
      <div className="panel-heading"><h2>Post history</h2></div>
      {dashboard.posts.length === 0 ? <div className="empty"><h3>Your workspace is ready</h3><p>Create a content brief to generate and review your first post.</p><button className="primary" type="button" onClick={onNew}>Create a post</button></div> :
        <ul className="post-list">{dashboard.posts.map((post) => <li key={post.id}>
          <button className="post-row" type="button" onClick={() => onOpen(post.id)}>
            <span><strong>{post.topic}</strong><small>{post.business}</small></span>
            <span className="post-badges">{post.jobs.length ? post.jobs.map((job) => <span key={job.id} className="destination-tag"><small>{platformName[job.platform]}</small><Badge status={job.state} /></span>) : <Badge status={post.decision ?? 'draft'} />}</span>
            <span className="row-arrow" aria-hidden="true">→</span>
          </button>
        </li>)}</ul>}
    </section>
  </>;
}

function App() {
  const [dashboard, setDashboard] = useState<Dashboard | null>();
  const [config, setConfig] = useState<DemoConfig>({
    live_ai_configured: false, mock_failure_simulation: false, media_max_bytes: 0, image_suggestions_configured: false,
  });
  const [page, setPage] = useState<'overview' | 'new' | 'post'>('overview');
  const [post, setPost] = useState<Post>();
  const [jobId, setJobId] = useState<string>();
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function refresh() {
    try {
      setDashboard(await request<Dashboard>('/dashboard'));
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) setDashboard(null);
      else setError(messageFor(reason));
    }
  }

  useEffect(() => {
    void refresh();
    void request<DemoConfig>('/demo').then(setConfig).catch((reason: unknown) => setError(messageFor(reason)));
  }, []);
  const signedIn = Boolean(dashboard);
  useEffect(() => {
    if (!signedIn) return;
    const timer = window.setInterval(() => { void refresh(); }, 4000);
    return () => window.clearInterval(timer);
  }, [signedIn]);

  async function run(task: () => Promise<void>) {
    setBusy(true);
    setError('');
    setNotice('');
    try { await task(); } catch (reason) { setError(messageFor(reason)); } finally { setBusy(false); }
  }

  function navigate(next: 'overview' | 'new' | 'post') {
    setError('');
    setNotice('');
    setJobId(undefined);
    setPage(next);
    window.scrollTo(0, 0);
  }

  function login(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      await request('/session', 'POST', { password });
      setPassword('');
      navigate('overview');
      await refresh();
    });
  }

  const messages = <>{error && <p className="error" role="alert">{error}</p>}{notice && <p className="success" role="status">{notice}</p>}</>;

  if (!dashboard) return (
    <main className="login">
      <div className="brand"><span className="brand-mark" aria-hidden="true" /> OmniStudio</div>
      <section className="panel login-panel">
        <h1>Social publishing workspace</h1>
        <p className="muted">Draft with AI, review your copy, and schedule posts for Facebook and Instagram.</p>
        {messages}
        {dashboard === undefined && !error ? <p>Connecting…</p> : <form className="fields" onSubmit={login}>
          <Field label="Demo password"><input autoComplete="current-password" type="password" required maxLength={128} value={password} onChange={(event) => setPassword(event.target.value)} /></Field>
          <button className="primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
        </form>}
      </section>
      <p className="muted">Demo publishing uses simulated social platforms.</p>
    </main>
  );

  function open(id: string) {
    void run(async () => { setPost(await request<Post>('/posts/' + id)); navigate('post'); });
  }
  function save(brief: Brief) {
    void run(async () => {
      setPost(await request<Post>('/posts', 'POST', brief));
      navigate('post');
      await refresh();
    });
  }
  const action: PostAction = (path, body, success) => {
    if (!post) return;
    void run(async () => {
      if (path.endsWith('/publish')) {
        await request<Job[]>(path, 'POST', body);
        setPost(await request<Post>('/posts/' + post.id));
      } else {
        setPost(await request<Post>(path, 'POST', body));
      }
      setNotice(success);
      await refresh();
    });
  };
  const currentJobs = dashboard.posts.find((item) => item.id === post?.id)?.jobs;
  const activePost = post && { ...post, jobs: (currentJobs?.length ?? 0) >= post.jobs.length ? (currentJobs ?? post.jobs) : post.jobs };
  return (
    <div className="shell">
      <header className="topbar">
        <button type="button" className="brand" onClick={() => navigate('overview')}><span className="brand-mark" aria-hidden="true" /> OmniStudio</button>
        <nav aria-label="Main navigation"><button type="button" aria-current={page === 'overview' ? 'page' : undefined} onClick={() => navigate('overview')}>Posts</button>
          <button type="button" onClick={() => { void run(async () => { await request('/session', 'DELETE'); setDashboard(null); setPost(undefined); navigate('overview'); }); }}>Sign out</button></nav>
      </header>
      <main className="workspace">
        <div className="page-heading">
          <div>{page !== 'overview' && <button type="button" className="text-button back" onClick={() => navigate('overview')}>← All posts</button>}
            <h1>{page === 'overview' ? 'Publishing dashboard' : page === 'new' ? 'Create a post' : post?.brief.topic}</h1>
            <p className="muted">{page === 'overview' ? 'Review drafts and track delivery across your social channels.' : page === 'new' ? 'Tell the AI what to write and which facts it can use.' : post?.brief.business}</p>
          </div>
          {page === 'overview' && <button className="primary" type="button" onClick={() => navigate('new')}>+ New post</button>}
        </div>
        {messages}
        {page === 'overview' && <Overview dashboard={dashboard} onOpen={open} onNew={() => navigate('new')} />}
        {page === 'new' && <BriefForm onSave={save} busy={busy} />}
        {page === 'post' && activePost && <PostEditor key={activePost.id + ':' + (activePost.revision?.id ?? 'new')} post={activePost} config={config} busy={busy} onAction={action} onJob={setJobId} />}
        {jobId && <JobPanel key={jobId} id={jobId} onClose={() => setJobId(undefined)} />}
      </main>
      <footer>OmniStudio <span>Facebook and Instagram · Mock publishing</span></footer>
    </div>
  );
}

createRoot(document.getElementById('root')!).render(<App />);
