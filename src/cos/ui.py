"""Server-rendered project console. No browser build step or dashboard repo."""

from __future__ import annotations

import re
from html import escape

from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.db.models import (
    Agent,
    Approval,
    Event,
    ExecutionBudget,
    MemoryEntry,
    Project,
    Task,
    TaskRun,
)
from cos.domain.enums import TaskStatus
from cos.services.evaluation import project_learning_summary

_CSS = """
:root { color-scheme:dark; --bg:#0f141b; --side:#0b1016; --panel:#171e28;
        --line:#283343; --text:#e6edf3; --muted:#94a3b8; --accent:#5cc8ff;
        --good:#5ddb9a; --warn:#ffb454; --bad:#ff7a7a; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text);
       font:14px/1.5 ui-sans-serif,system-ui,-apple-system,Segoe UI,sans-serif; }
a { color:var(--accent); text-decoration:none; }
a:hover { text-decoration:underline; }
.app { display:flex; min-height:100vh; }
.sidebar { width:250px; flex:0 0 250px; background:var(--side);
           border-right:1px solid var(--line); padding:18px 14px;
           position:sticky; top:0; height:100vh; overflow:auto; }
.brand { font-size:17px; font-weight:700; letter-spacing:.2px; }
.brand small { display:block; color:var(--muted); font-weight:400; font-size:12px; }
.nav-label { margin:20px 8px 8px; color:var(--muted); font-size:11px;
             text-transform:uppercase; letter-spacing:.09em; }
.nav a { display:flex; align-items:center; gap:8px; padding:8px 10px;
         border-radius:7px; color:var(--text); }
.nav a:hover { background:#17202c; text-decoration:none; }
.nav a.active { background:#1d2a3a; color:var(--accent); }
.nav .dot { width:8px; height:8px; border-radius:50%; background:var(--muted); flex:0 0 8px; }
.nav .dot.active { background:var(--good); }
.nav .name { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.nav .badge { color:var(--muted); font-size:11px; }
.main { flex:1; min-width:0; }
.topbar { padding:14px 24px; border-bottom:1px solid var(--line);
          display:flex; align-items:center; justify-content:space-between; gap:16px;
          flex-wrap:wrap; }
.crumb { color:var(--muted); font-size:13px; }
.crumb b { color:var(--text); }
.stats { display:flex; gap:8px; flex-wrap:wrap; }
.stat { background:var(--panel); border:1px solid var(--line); border-radius:999px;
        padding:3px 10px; font-size:12px; color:var(--muted); }
.stat b { color:var(--text); }
.content { padding:20px 24px 32px; display:grid; gap:16px; max-width:1500px; }
.card { background:var(--panel); border:1px solid var(--line);
        border-radius:10px; padding:16px 18px; }
.card h2 { font-size:14px; margin:0 0 12px; color:var(--accent);
           display:flex; align-items:center; justify-content:space-between; gap:10px; }
.card h2 .hint { color:var(--muted); font-weight:400; font-size:12px; }
.grid2 { display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); gap:16px; }
.hero { display:flex; justify-content:space-between; align-items:flex-start; gap:16px; flex-wrap:wrap; }
.hero h1 { margin:0 0 4px; font-size:22px; }
.meta { display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr));
        gap:10px 18px; margin-top:12px; }
.meta div { min-width:0; }
.meta span { display:block; color:var(--muted); font-size:11px; }
.meta code { word-break:break-all; }
.actions { display:flex; gap:8px; flex-wrap:wrap; }
details.action { margin-right:8px; }
details.action > summary { cursor:pointer; list-style:none; }
details.action > summary::-webkit-details-marker { display:none; }
.form { margin-top:10px; padding:12px; border:1px solid var(--line);
        border-radius:8px; background:#121924; display:grid; gap:8px; width:min(480px,90vw); }
.form label { display:grid; gap:4px; font-size:12px; color:var(--muted); }
input, select, textarea { width:100%; background:#0d131c; color:var(--text);
        border:1px solid var(--line); border-radius:6px; padding:7px 9px; font:inherit; }
input:focus, select:focus, textarea:focus { outline:1px solid var(--accent); border-color:var(--accent); }
textarea { resize:vertical; min-height:64px; }
.btn { display:inline-block; background:#222e3d; color:var(--text); border:1px solid var(--line);
       border-radius:7px; padding:7px 12px; cursor:pointer; font:inherit; font-size:13px; }
.btn:hover { background:#2b3a4d; text-decoration:none; }
.btn.primary { background:#1d4f6b; border-color:#2b6f96; color:#eaf7ff; }
.btn.good { background:#1c5138; border-color:#2b7a55; color:#e6fff1; }
.btn.danger { background:#54262b; border-color:#7a353c; color:#ffecef; }
.btn.small { padding:4px 8px; font-size:12px; }
.btn:disabled { opacity:.55; cursor:wait; }
.inline-form { display:inline; margin:0; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th, td { text-align:left; padding:7px 8px; border-bottom:1px solid var(--line);
         vertical-align:top; }
th { color:var(--muted); font-weight:600; font-size:12px; }
tbody tr:last-child td { border-bottom:0; }
code { color:var(--accent); }
.muted { color:var(--muted); }
.pill { display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px;
        background:#243044; border:1px solid #33445c; white-space:nowrap; }
.s-completed, .s-granted, .s-done { background:#173c2c; border-color:#2b6b4b; color:var(--good); }
.s-running, .s-assigned, .s-working { background:#1d3a52; border-color:#2b6288; color:var(--accent); }
.s-ready, .s-planned, .s-idle { background:#3a3320; border-color:#6b5a2b; color:var(--warn); }
.s-blocked, .s-failed, .s-rejected, .s-cancelled, .s-expired { background:#45242a; border-color:#794049; color:var(--bad); }
.s-approval-required, .s-high, .s-critical { background:#4a2a17; border-color:#8a4d22; color:var(--warn); }
.s-review { background:#2a2748; border-color:#46417d; color:#c9c2ff; }
.steps { counter-reset:step; margin:0; padding-left:0; list-style:none; display:grid; gap:8px; }
.steps li { counter-increment:step; padding-left:30px; position:relative; color:var(--muted); }
.steps li::before { content:counter(step); position:absolute; left:0; top:1px; width:20px; height:20px;
        border-radius:50%; background:#223044; color:var(--accent); text-align:center; font-size:12px; line-height:20px; }
.steps b { color:var(--text); }
.toast { position:fixed; right:20px; bottom:20px; max-width:420px; padding:10px 14px;
         border-radius:8px; background:#243044; border:1px solid var(--line);
         box-shadow:0 8px 24px #0008; opacity:0; transform:translateY(8px);
         pointer-events:none; transition:.18s; z-index:10; font-size:13px; }
.toast.show { opacity:1; transform:none; }
.toast.ok { border-color:#2b6b4b; color:var(--good); }
.toast.err { border-color:#794049; color:var(--bad); }
.empty { color:var(--muted); font-style:italic; }
.footer { color:var(--muted); font-size:12px; }
@media (max-width:900px) { .app { display:block; } .sidebar { width:auto; height:auto; position:static; } }
"""

_JS = """
const toast = document.getElementById('toast');
let toastTimer;
function notify(message, ok) {
  toast.textContent = message;
  toast.className = 'toast show ' + (ok ? 'ok' : 'err');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.className = 'toast'; }, 4000);
}
try {
  const saved = sessionStorage.getItem('cosToast');
  if (saved) {
    const item = JSON.parse(saved);
    notify(item.message, item.ok);
    sessionStorage.removeItem('cosToast');
  }
} catch (_) {}

document.querySelectorAll('form[data-url]').forEach((form) => {
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    const payload = {};
    form.querySelectorAll('[name]').forEach((el) => {
      const type = el.dataset.type || 'string';
      let value = el.type === 'checkbox' ? el.checked : el.value;
      if (type === 'bool') {
        value = typeof value === 'string' ? /^(true|1|yes)$/i.test(value) : Boolean(value);
      }
      else if (type === 'int') value = value === '' ? null : Number(value);
      else if (type === 'list') value = value.split(/[\\n,]/).map((s) => s.trim()).filter(Boolean);
      else if (value === '') value = null;
      payload[el.name] = value;
    });
    try {
      const response = await fetch(form.dataset.url, {
        method: form.dataset.method || 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      let body;
      try { body = await response.json(); } catch (_) { body = { detail: await response.text() }; }
      if (!response.ok) throw new Error(body.detail || 'Request failed');
      let message = 'Done. Refreshing…';
      const job = body.job || (body.job_id ? { id: body.job_id } : null);
      if (job) {
        message = `Started ${body.kind || 'job'} ${job.id}.`;
        notify(message, true);
        const poll = async () => {
          try {
            const response = await fetch('/jobs/' + encodeURIComponent(job.id));
            if (!response.ok) throw new Error('Could not read job status');
            const state = await response.json();
            if (state.status === 'succeeded') {
              const result = state.result || {};
              let finalMessage = `${job.id} finished.`;
              if (Array.isArray(result.scheduled)) {
                finalMessage = result.scheduled.length
                  ? `Scheduled ${result.scheduled.length} task(s): ${result.scheduled.join(', ')}`
                  : 'No ready tasks to schedule.';
              } else if (result.task_id) {
                finalMessage = `${result.task_id} is ${result.run_status || 'updated'}.`;
              }
              notify(finalMessage, true);
              try { sessionStorage.setItem('cosToast', JSON.stringify({ message: finalMessage, ok: true })); } catch (_) {}
              setTimeout(() => location.reload(), 400);
              return;
            }
            if (state.status === 'failed') {
              notify(state.error || `${job.id} failed`, false);
              if (button) button.disabled = false;
              return;
            }
            setTimeout(poll, 1000);
          } catch (error) {
            notify(error.message || 'Job status failed', false);
            if (button) button.disabled = false;
          }
        };
        setTimeout(poll, 600);
        return;
      }
      if (Array.isArray(body.scheduled)) {
        message = body.scheduled.length
          ? `Scheduled ${body.scheduled.length} task(s): ${body.scheduled.join(', ')}`
          : 'No ready tasks to schedule.';
      } else if (body.id) {
        message = `${body.id} ${body.status ? `is ${body.status}` : 'saved'}.`;
      } else if (body.status) {
        message = `Now ${body.status}.`;
      }
      notify(message, true);
      try { sessionStorage.setItem('cosToast', JSON.stringify({ message, ok: true })); } catch (_) {}
      setTimeout(() => location.reload(), 150);
    } catch (error) {
      notify(error.message || 'Request failed', false);
      if (button) button.disabled = false;
    }
  });
});
setInterval(() => {
  const tag = document.activeElement && document.activeElement.tagName;
  if (tag !== 'INPUT' && tag !== 'TEXTAREA' && tag !== 'SELECT') location.reload();
}, 30000);
"""


def _e(value: object) -> str:
    return escape(str(value if value is not None else "-"), quote=True)


def _slug(value: object) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", str(value).lower()).strip("-") or "none"


def _pill(value: object) -> str:
    return f'<span class="pill s-{_slug(value)}">{_e(value)}</span>'


def _table(headers: list[str], rows: list[list[object]], empty: str = "Nothing here yet.") -> str:
    if not rows:
        return f'<p class="empty">{_e(empty)}</p>'
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _hidden(name: str, value: object, kind: str = "string") -> str:
    return (
        f'<input type="hidden" name="{_e(name)}" data-type="{_e(kind)}" '
        f'value="{_e(value)}">'
    )


def _action_form(
    url: str,
    label: str,
    fields: list[tuple[str, object, str]],
    *,
    cls: str = "btn small",
    method: str = "POST",
) -> str:
    hidden = "".join(_hidden(name, value, kind) for name, value, kind in fields)
    return (
        f'<form class="inline-form" data-url="{_e(url)}" data-method="{_e(method)}">'
        f"{hidden}<button type=\"submit\" class=\"{_e(cls)}\">{_e(label)}</button></form>"
    )


def _counts(tasks: list[Task]) -> dict[str, int]:
    counts = {status.value: 0 for status in TaskStatus}
    for task in tasks:
        if task.status in counts:
            counts[task.status] += 1
    return counts


# The dashboard deliberately shows a short, human-readable lifecycle. The
# underlying state machine is unchanged; these are just presentation labels.
_STATUS_LABELS: dict[str, str] = {
    "inbox": "Queued",
    "planned": "Queued",
    "ready": "Ready",
    "assigned": "Working",
    "running": "Working",
    "review": "Review",
    "approval_required": "Approval",
    "blocked": "Needs attention",
    "failed": "Needs attention",
    "completed": "Done",
    "cancelled": "Cancelled",
}

# One contextual action per state. Everything else stays available in the API.
_NEXT_ACTION: dict[str, tuple[str, str, str]] = {
    "inbox": ("/prepare", "Ready", "Prepare"),
    "planned": ("/prepare", None, "Prepare"),
    "assigned": ("/transition", "running", "Start"),
    "running": ("/transition", "review", "Review"),
    "review": ("/review", None, "Complete"),
    "blocked": ("/transition", "ready", "Retry"),
    "failed": ("/transition", "ready", "Retry"),
    "approval_required": ("/resume", None, "Resume"),
}


def _stats_line(counts: dict[str, int]) -> str:
    pairs = (
        ("Ready", counts["ready"] + counts["inbox"] + counts["planned"]),
        ("Working", counts["assigned"] + counts["running"]),
        ("Review", counts["review"]),
        ("Approval", counts["approval_required"]),
        ("Needs attention", counts["blocked"] + counts["failed"]),
        ("Done", counts["completed"]),
    )
    return "".join(
        f'<span class="stat">{_e(label)} <b>{value}</b></span>'
        for label, value in pairs
    )


def render_dashboard(session: Session, project_id: str | None = None) -> str:
    projects = list(session.scalars(select(Project).order_by(Project.name)).all())
    selected = next((p for p in projects if p.id == project_id), None) if project_id else None
    missing = bool(project_id and selected is None)

    all_tasks = list(session.scalars(select(Task).order_by(Task.created_at.desc())).all())
    tasks = [t for t in all_tasks if t.project_id == selected.id] if selected else all_tasks
    task_project = {t.id: t.project_id for t in all_tasks}

    agents = list(session.scalars(select(Agent).order_by(Agent.name)).all())
    # The PM remains a persistent internal role, but the simplified console
    # presents only the specialists that execute work.
    visible_agents = [a for a in agents if a.role != "pm"]
    project_agents = (
        [a for a in visible_agents if a.project_id == selected.id]
        if selected else visible_agents
    )

    approvals = list(
        session.scalars(
            select(Approval)
            .where(Approval.status == "pending")
            .order_by(Approval.requested_at)
        ).all()
    )
    pending_task_approvals = {
        approval.subject_id
        for approval in approvals
        if approval.subject_type == "task"
    }
    all_events = list(
        session.scalars(select(Event).order_by(Event.sequence.desc()).limit(40)).all()
    )
    events = [e for e in all_events if e.project_id == selected.id] if selected else all_events
    budgets = list(session.scalars(select(ExecutionBudget)).all())
    budget = next(
        (b for b in budgets if b.scope_type == "project" and b.scope_id == selected.id),
        None,
    ) if selected else None
    all_runs = list(
        session.scalars(select(TaskRun).order_by(TaskRun.created_at.desc()).limit(20)).all()
    )
    runs = [
        r for r in all_runs if task_project.get(r.task_id) == selected.id
    ] if selected else all_runs
    memory = list(
        session.scalars(
            select(MemoryEntry)
            .where(MemoryEntry.scope == "project", MemoryEntry.scope_id == selected.id)
            .order_by(MemoryEntry.key)
        ).all()
    ) if selected else []
    learning = project_learning_summary(session, selected.id) if selected else None

    counts = _counts(all_tasks)
    project_counts = {p.id: 0 for p in projects}
    for task in all_tasks:
        if task.status not in ("completed", "cancelled"):
            project_counts[task.project_id] = project_counts.get(task.project_id, 0) + 1

    # Sidebar navigation.
    overview_active = "" if selected else " active"
    nav_projects = "".join(
        f'<a class="{"active" if selected and selected.id == p.id else ""}" '
        f'href="/ui?project={_e(p.id)}">'
        f'<span class="dot {"active" if p.status == "active" else ""}"></span>'
        f'<span class="name">{_e(p.name)}</span>'
        f'<span class="badge">{project_counts.get(p.id, 0)}</span></a>'
        for p in projects
    ) or '<p class="muted" style="padding:0 10px">No projects yet.</p>'
    sidebar = f"""<aside class="sidebar">
<div class="brand">Chief of Staff<small>local orchestration console</small></div>
<div class="nav-label">Workspace</div>
<nav class="nav"><a class="{overview_active}" href="/ui">Overview</a></nav>
<div class="nav-label">Projects</div>
<nav class="nav">{nav_projects}</nav>
<div class="nav-label">Reference</div>
<nav class="nav"><a href="/state">Raw state (JSON)</a><a href="/docs">API docs</a></nav>
<div class="footer" style="margin-top:24px;padding:0 10px">
Auto-refresh every 30s.<br>SQLite is the source of truth.
</div></aside>"""

    crumb = "Overview" if not selected else f"Projects / <b>{_e(selected.name)}</b>"
    topbar = f"""<div class="topbar"><div class="crumb">{crumb}</div>
<div class="stats">{_stats_line(counts)}</div></div>"""

    notice = (
        '<section class="card"><p class="empty">That project was not found. '
        '<a href="/ui">Return to overview</a>.</p></section>'
        if missing else ""
    )

    if selected:
        meta = f"""<div class="meta">
<div><span>Status</span>{_pill(selected.status)}</div>
<div><span>Slug</span><code>{_e(selected.slug)}</code></div>
<div><span>Workspace</span>{_e(selected.workspace_id or 'not attached')}</div>
<div><span>Budget</span>{_e(budget.spent_runs if budget else 0)}/{_e(budget.max_runs if budget and budget.max_runs is not None else '∞')} runs</div>
<div><span>Directory</span><code>{_e(selected.cwd)}</code></div>
</div>"""
        project_form = f"""<details class="action"><summary class="btn primary">+ New task</summary>
<form class="form" data-url="/tasks">
<label>Title<input name="title" required></label>
<label>Description<textarea name="description"></textarea></label>
<label>Acceptance criteria (one per line)<textarea name="acceptance_criteria" data-type="list"></textarea></label>
<label>Expected outcome<input name="expected_outcome"></label>
<div style="display:flex;gap:8px;flex-wrap:wrap">
<label style="flex:1">Priority<select name="priority"><option>low</option><option selected>medium</option><option>high</option><option>critical</option></select></label>
<label style="flex:1">Required role<select name="required_role"><option value="">any</option>{''.join(f'<option>{_e(r)}</option>' for r in ('developer','architect','researcher','reviewer','qa','analyst','writer','automation','pm'))}</select></label>
</div>
<label style="display:flex;align-items:center;gap:8px"><input type="checkbox" name="requires_approval" data-type="bool" style="width:auto"> Requires human approval</label>
{_hidden('project_id', selected.id)}
<button type="submit" class="btn primary">Create task</button>
</form></details>"""
        memory_form = f"""<details class="action"><summary class="btn">+ Memory note</summary>
<form class="form" data-url="/memory">
<label>Key<input name="key" required></label>
<label>Note<textarea name="text" required></textarea></label>
<label>Tags (comma separated)<input name="tags" data-type="list"></label>
{_hidden('scope', 'project')}{_hidden('scope_id', selected.id)}
<button type="submit" class="btn">Store note</button>
</form></details>"""
        approval_form = f"""<details class="action"><summary class="btn">+ Request approval</summary>
<form class="form" data-url="/approvals/request">
<label>Action<input name="action" placeholder="deploy.production" required></label>
<label>Rationale<textarea name="rationale" required></textarea></label>
<label>Risk<select name="risk"><option>low</option><option>medium</option><option selected>high</option><option>critical</option></select></label>
{_hidden('project_id', selected.id)}{_hidden('actor', 'you')}
<button type="submit" class="btn">Request</button>
</form></details>"""
        actions = f"""<section class="card"><h2>Orchestrate <span class="hint">Create task → Schedule → Review → Done</span></h2>
<div class="actions">{project_form}
{_action_form('/schedule', 'Schedule ready', [('project_id', selected.id, 'string'), ('max_tasks', 4, 'int'), ('background', True, 'bool')], cls='btn primary')}
{memory_form}{approval_form}</div></section>"""
    else:
        meta = ""
        actions = f"""<section class="card"><h2>Get started <span class="hint">orchestration happens from a project view</span></h2>
<div class="actions"><details class="action" open><summary class="btn primary">+ Add project</summary>
<form class="form" data-url="/projects">
<label>Name<input name="name" required></label>
<label>Directory<input name="cwd" placeholder="..\\my_project" required></label>
<div style="display:flex;gap:8px;flex-wrap:wrap">
<label style="flex:1">Slug (optional)<input name="slug"></label>
<label style="flex:1">Max runs<input name="max_runs" data-type="int" placeholder="20"></label>
</div>
<label>Description<input name="description"></label>
<label>Owner<input name="owner"></label>
<button type="submit" class="btn primary">Register project</button>
</form></details></div></section>"""
        guide = """<section class="card"><h2>How orchestration works</h2>
<ol class="steps">
<li><b>Open a project</b> from the sidebar to see its board and budget.</li>
<li><b>Create a task</b> — it goes straight to <b>Ready</b>.</li>
<li><b>Schedule ready</b> to assign work to project-scoped specialists.</li>
<li><b>Review</b> the result and decide any <b>pending approvals</b> here.</li>
<li><b>Complete</b> the task when it looks right.</li>
</ol>
<p class="muted" style="margin:12px 0 0">With <code>COS_RUNTIME=model</code>, the app's tool-using agent reads the project, proposes scoped edits/commands, and pauses for approval when needed; Schedule then runs in the background and the console polls for progress. Writes and commands are approved here, by a human. With <code>auto</code>, this screen keeps the deterministic dry run; live Herdr control stays host-only and optional.</p>
</section>"""
        project_cards = "".join(
            f'<a class="card" style="display:block" href="/ui?project={_e(p.id)}">'
            f'<b>{_e(p.name)}</b> {_pill(p.status)}<br>'
            f'<span class="muted"><code>{_e(p.slug)}</code> · {project_counts.get(p.id, 0)} open task(s)</span></a>'
            for p in projects
        ) or '<p class="empty">No projects registered yet.</p>'
        overview_cards = f"""<section class="card"><h2>Projects <span class="hint">click to open</span></h2>
<div class="grid2">{project_cards}</div></section>"""

    board_headers = ["ID"] + (["Project"] if not selected else []) + [
        "Title", "Status", "Priority", "Owner", "Action"
    ]
    board_rows = []
    for task in tasks[:60]:
        if task.status == "approval_required" and task.id in pending_task_approvals:
            next_cell = '<span class="muted">Decide approval below</span>'
        else:
            action = _NEXT_ACTION.get(task.status)
            if action is None:
                next_cell = (
                    '<span class="muted">Schedule above</span>' if task.status == "ready"
                    else '<span class="muted">—</span>'
                )
            else:
                suffix, status, label = action
                url = f"/tasks/{_e(task.id)}{suffix}"
                if suffix == "/review":
                    fields = [("approve", True, "bool"), ("reviewer", "you", "string")]
                else:
                    fields = (
                        []
                        if suffix in ("/prepare", "/resume")
                        else [("status", status, "string")]
                    )
                next_cell = _action_form(url, label, fields, cls="btn small")
        cells = [
            f"<code>{_e(task.id)}</code>",
            *([f'<span class="muted">{_e(task_project.get(task.id))}</span>'] if not selected else []),
            _e(task.title),
            _pill(_STATUS_LABELS.get(task.status, task.status)),
            _e(task.priority),
            _e(task.required_role or task.assigned_agent_id or "unassigned"),
            next_cell,
        ]
        board_rows.append(cells)
    board = f"""<section class="card"><h2>Task board <span class="hint">{len(tasks)} task(s)</span></h2>
{_table(board_headers, board_rows, 'No tasks yet. Create one above.')}</section>"""

    approval_rows = []
    for approval in approvals:
        decide = (
            f'<form class="inline-form" data-url="/approvals/{_e(approval.id)}/decide">'
            f'<select name="decision" required style="width:auto">'
            f'<option value="" selected>choose…</option>'
            f'<option value="granted">grant</option>'
            f'<option value="rejected">reject</option></select> '
            f'<input name="decided_by" value="you" style="width:90px"> '
            f'<button type="submit" class="btn small good">Decide</button></form>'
        )
        approval_rows.append([
            f"<code>{_e(approval.id)}</code>",
            _e(approval.action),
            _pill(approval.risk),
            _e((approval.rationale or "")[:100]),
            _e(approval.requested_by),
            _e((approval.evidence_ref or "").split("\\")[-1].split("/")[-1] or "—"),
            decide,
        ])
    approval_card = f"""<section class="card"><h2>Pending approvals <span class="hint">human decision only</span></h2>
{_table(['ID','Action','Risk','Rationale','Requested by','Evidence','Decision'],approval_rows,'Queue is clear.')}</section>"""

    agent_rows = [
        [_e(a.name), _e(a.role), _e(a.scope), _e(a.kind), _pill(a.status), _e(a.herdr_pane_id or "-")]
        for a in (project_agents if selected else agents)
    ]
    agent_card = f"""<section class="card"><h2>Specialists <span class="hint">{'project-scoped' if selected else 'all'}</span></h2>
{_table(['Name','Role','Scope','Kind','Status','Pane'],agent_rows)}</section>"""

    run_rows = [
        [f"<code>{_e(r.id)}</code>", _e(r.task_id), _e(r.herdr_agent_name or "-"),
         _pill(r.status), _e((r.error or "")[:100])]
        for r in runs
    ]
    run_card = f"""<section class="card"><h2>Recent runs</h2>
{_table(['ID','Task','Agent','Status','Error'],run_rows)}</section>"""

    event_rows = [
        [_e(e.sequence), _e(e.event_type), _e(e.aggregate_id), _e(e.actor)]
        for e in events
    ]
    event_card = f"""<section class="card"><h2>Recent events</h2>
{_table(['Seq','Event','Aggregate','Actor'],event_rows)}</section>"""

    tool_events = [e for e in events if e.event_type.startswith("TOOL_")]
    tool_rows = [
        [
            f"<code>{_e(e.task_id or '-')}</code>",
            _e(e.event_type),
            _e((e.payload or {}).get("tool", "-")),
            _e((e.payload or {}).get("error") or (e.payload or {}).get("approval_id") or (e.payload or {}).get("path") or (e.payload or {}).get("command") or "-"),
        ]
        for e in tool_events[:20]
    ]
    tool_card = f"""<section class="card"><h2>Tool activity <span class="hint">scoped project tools</span></h2>
{_table(['Task','Event','Tool','Detail'],tool_rows,'No tool activity yet. Run a task with COS_RUNTIME=model.')}</section>"""

    budget_rows = [
        [_e(b.scope_type), _e(b.scope_id),
         f"{_e(b.spent_runs)}/{_e(b.max_runs if b.max_runs is not None else '∞')}",
         f"{_e(b.spent_minutes)}/{_e(b.max_minutes if b.max_minutes is not None else '∞')}"]
        for b in budgets
    ]
    budget_card = f"""<section class="card"><h2>Budgets</h2>
{_table(['Scope','ID','Runs','Minutes'],budget_rows)}</section>"""

    memory_rows = [[_e(m.key), _e(m.content_text or m.content_ref)] for m in memory]
    memory_card = ""
    if selected:
        memory_card = f"""<section class="card"><h2>Project memory</h2>
{_table(['Key','Note'],memory_rows,'No notes stored for this project.')}</section>"""

    evaluation_rows = []
    if learning:
        for item in learning["latest"]:
            evaluation_rows.append([
                f"<code>{_e(item['task_id'])}</code>",
                f"{_e(item['score'])}/100 ({_e(item['grade'])})",
                _e("accepted" if item["approved"] else "rejected"),
                _e(item["lesson"]),
            ])
    average = learning["average_score"] if learning else None
    average_text = f"average {average}/100" if average is not None else "no reviews yet"
    common = "".join(
        f"<li>{_e(lesson)}</li>" for lesson in (learning or {}).get("common_lessons", [])
    )
    evaluation_card = ""
    if selected:
        evaluation_card = f"""<section class="card"><h2>Evaluation <span class="hint">{_e(average_text)}</span></h2>
{_table(['Task','Score','Outcome','Lesson'],evaluation_rows,'No evaluations recorded yet. Complete a review to start learning.')}
{('<ul>' + common + '</ul>') if common else ''}</section>"""

    hero = ""
    if selected:
        description = f'<p class="muted">{_e(selected.description)}</p>' if selected.description else ""
        hero = f"""<section class="card"><div class="hero"><div>
<h1>{_e(selected.name)}</h1>{description}</div><div class="stats">{_stats_line(_counts(tasks))}</div></div>
{meta}</section>"""

    content = "".join(
        part for part in (
            notice, hero, actions, guide if not selected else "",
            overview_cards if not selected else "", board, approval_card,
            tool_card, agent_card, memory_card, evaluation_card, run_card,
            event_card, budget_card,
        ) if part
    )

    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Chief of Staff</title><style>{_CSS}</style></head><body>
<div class="app">{sidebar}<main class="main">{topbar}
<div class="content">{content}</div></main></div>
<div id="toast" class="toast"></div><script>{_JS}</script></body></html>"""
