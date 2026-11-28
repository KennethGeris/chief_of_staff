"""Minimal server-rendered dashboard. No browser build step or dashboard repo."""

from __future__ import annotations

from html import escape
from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.db.models import (
    Agent,
    Approval,
    Event,
    ExecutionBudget,
    Project,
    Task,
    TaskRun,
)
from cos.domain.enums import TaskStatus

_CSS = """
:root { color-scheme: dark; --bg:#11151c; --panel:#1a2029; --line:#2b3543;
        --text:#e6edf3; --muted:#9aa9bb; --accent:#5cc8ff; --warn:#ffb454; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text);
       font:14px/1.5 ui-sans-serif,system-ui,-apple-system,Segoe UI,sans-serif; }
header { padding:18px 24px; border-bottom:1px solid var(--line); }
h1 { margin:0; font-size:20px; }
h2 { font-size:15px; margin:0 0 10px; color:var(--accent); }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr));
        gap:16px; padding:16px 24px; }
.panel { background:var(--panel); border:1px solid var(--line); border-radius:8px;
         padding:16px; overflow-x:auto; }
.wide { grid-column:1/-1; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th,td { text-align:left; padding:6px 8px; border-bottom:1px solid var(--line);
        vertical-align:top; }
th { color:var(--muted); font-weight:600; }
code { color:var(--accent); }
.muted { color:var(--muted); }
.pill { display:inline-block; padding:2px 8px; border-radius:999px;
        background:#243044; font-size:12px; }
.warn { color:var(--warn); }
ul { margin:0; padding-left:18px; }
.footer { padding:0 24px 24px; color:var(--muted); font-size:12px; }
"""


def _e(value: object) -> str:
    return escape(str(value if value is not None else "-"))


def _table(headers: list[str], rows: list[list[object]], empty: str = "None") -> str:
    if not rows:
        return f'<p class="muted">{_e(empty)}</p>'
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def render_dashboard(session: Session) -> str:
    projects = list(session.scalars(select(Project).order_by(Project.created_at)).all())
    tasks = list(session.scalars(select(Task).order_by(Task.created_at.desc())).all())
    agents = list(session.scalars(select(Agent).order_by(Agent.name)).all())
    approvals = list(
        session.scalars(
            select(Approval)
            .where(Approval.status == "pending")
            .order_by(Approval.requested_at)
        ).all()
    )
    events = list(session.scalars(select(Event).order_by(Event.sequence.desc()).limit(12)).all())
    budgets = list(session.scalars(select(ExecutionBudget)).all())
    runs = list(
        session.scalars(select(TaskRun).order_by(TaskRun.created_at.desc()).limit(10)).all()
    )

    counts = {status.value: 0 for status in TaskStatus}
    for task in tasks:
        if task.status in counts:
            counts[task.status] += 1

    board_rows = [
        [
            f"<code>{_e(t.id)}</code>",
            f"{_e(t.title)}",
            f'<span class="pill">{_e(t.status)}</span>',
            _e(t.priority),
            _e(t.required_role or t.assigned_agent_id or "-"),
        ]
        for t in tasks[:40]
    ]
    project_rows = [
        [
            f"<code>{_e(p.id)}</code>",
            _e(p.slug),
            _e(p.status),
            _e(p.cwd),
            _e(p.manager_agent_id or "-"),
        ]
        for p in projects
    ]
    agent_rows = [
        [
            _e(a.name),
            _e(a.role),
            _e(a.scope),
            _e(a.kind),
            _e(a.status),
            _e(a.herdr_pane_id or "-"),
        ]
        for a in agents
    ]
    approval_rows = [
        [
            f"<code>{_e(a.id)}</code>",
            _e(a.action),
            f'<span class="{"warn" if a.risk in ("high", "critical") else ""}">{_e(a.risk)}</span>',
            _e(a.requested_by),
        ]
        for a in approvals
    ]
    run_rows = [
        [
            f"<code>{_e(r.id)}</code>",
            _e(r.task_id),
            _e(r.herdr_agent_name or "-"),
            _e(r.status),
            _e((r.error or "")[:80]),
        ]
        for r in runs
    ]
    event_rows = [
        [_e(e.sequence), _e(e.event_type), _e(e.aggregate_id), _e(e.actor)]
        for e in events
    ]
    budget_rows = [
        [
            _e(b.scope_type),
            _e(b.scope_id),
            f"{_e(b.spent_runs)}/{_e(b.max_runs if b.max_runs is not None else '∞')}",
            f"{_e(b.spent_minutes)}/{_e(b.max_minutes if b.max_minutes is not None else '∞')}",
        ]
        for b in budgets
    ]
    status_line = " · ".join(f"{k}: {v}" for k, v in counts.items())

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="30">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Chief of Staff</title><style>{_CSS}</style></head>
<body><header><h1>Chief of Staff — local orchestration</h1>
<div class="muted">{_e(status_line)}</div></header>
<div class="grid">
<section class="panel"><h2>Projects</h2>{_table(['ID','Slug','Status','CWD','PM'],project_rows)}</section>
<section class="panel"><h2>Pending approvals</h2>{_table(['ID','Action','Risk','Requested by'],approval_rows)}</section>
<section class="panel"><h2>Agents</h2>{_table(['Name','Role','Scope','Kind','Status','Pane'],agent_rows)}</section>
<section class="panel"><h2>Budgets</h2>{_table(['Scope','ID','Runs','Minutes'],budget_rows)}</section>
<section class="panel wide"><h2>Task board</h2>{_table(['ID','Title','Status','Priority','Owner'],board_rows)}</section>
<section class="panel"><h2>Recent runs</h2>{_table(['ID','Task','Agent','Status','Error'],run_rows)}</section>
<section class="panel"><h2>Recent events</h2>{_table(['Seq','Event','Aggregate','Actor'],event_rows)}</section>
</div><div class="footer">SQLite is the source of truth. Auto-refreshes every 30s.</div>
</body></html>"""
