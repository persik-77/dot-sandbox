const M = JSON.parse(document.getElementById('model').textContent);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
const when = ms => ms ? new Date(ms).toISOString().slice(0, 16).replace('T', ' ') + ' UTC' : '—';
const ago = ms => { const m = Math.round((M.generated_ms - ms) / 60000); return m < 1 ? 'now' : m < 60 ? m + ' min ago' : Math.round(m / 60) + ' h ago'; };
const LABEL = {verified: 'Verified', working: 'Working', waiting_for_client: 'Waiting for client', waiting_dependency: 'Waiting for steps',
  ambiguous_delivery: 'Uncertain — inspect', blocked: 'Blocked', failed: 'Failed', retry_delay: 'Retry delay', queued: 'Queued',
  paused: 'Paused', cancelled: 'Cancelled'};
const TONE = {verified: 'ok', working: 'run', queued: 'run', retry_delay: 'run', waiting_for_client: 'warn', waiting_dependency: 'idle',
  ambiguous_delivery: 'bad', blocked: 'bad', failed: 'bad', paused: 'idle', cancelled: 'idle'};
const STAGE = {submitted: 'Submitted', tests_passed: 'Tests passed', reviewed: 'Reviewed', integrated: 'Integrated', deployed: 'Deployed', live_verified: 'Live verified'};
const steps = () => M.projects.flatMap(p => p.plans.flatMap(pl => pl.steps.map(s => ({p, pl, s}))));
function header(root, title) {
  const h = el('header', 'top');
  h.append(el('h1', '', title));
  const meta = el('p', 'meta', `${M.schema} · ${M.source} · generated ${when(M.generated_ms)} · read-only`);
  h.append(meta);
  if (M.fixture_note) h.append(el('p', 'note', 'PROTOTYPE — ' + M.fixture_note));
  root.append(h);
}
function commands(s) {
  const d = el('details', 'cmds');
  d.append(el('summary', '', 'Owner commands (copy; the page runs nothing)'));
  for (const [k, v] of Object.entries(s.actions)) { const r = el('div', 'cmd'); r.append(el('b', '', k), el('code', '', v)); d.append(r); }
  return d;
}
