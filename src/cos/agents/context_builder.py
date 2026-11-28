from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from cos.config import Settings
from cos.db.models import Agent, AgentMessage, Task, TaskRun
from cos.domain.enums import MessageType
from cos.schemas.messages import MessageEnvelope, TaskAssignmentPayload
from cos.services.ids import next_id
from cos.services.memory import scoped_memory


def build_assignment_packet(
    session: Session,
    *,
    task: Task,
    run: TaskRun,
    agent: Agent,
    settings: Settings,
) -> tuple[Path, dict]:
    settings.ensure_dirs()
    message_id = next_id(session, "MSG")
    packet_path = settings.messages_dir / f"{message_id}.json"
    result_path = settings.results_dir / f"{run.id}.json"

    memory = [
        {
            "scope": entry.scope,
            "key": entry.key,
            "content": entry.content_text or entry.content_ref or "",
        }
        for entry in scoped_memory(session, project_id=task.project_id, agent=agent)
    ]

    payload = TaskAssignmentPayload(
        objective=task.expected_outcome or task.description or task.title,
        acceptance_criteria=list(task.acceptance_criteria or []),
        priority=task.priority,
        context_packet=str(packet_path),
        result_path=str(result_path),
        result_schema="task_result.v1",
        permissions=list(agent.permissions or []),
        budget={},
        requires_approval=bool(task.requires_approval),
    ).model_dump(mode="json")
    payload["memory"] = memory
    payload["project_id"] = task.project_id
    payload["task_id"] = task.id
    payload["isolation"] = task.isolation or {}

    envelope = MessageEnvelope(
        message_id=message_id,
        type="TASK_ASSIGNMENT",
        correlation_id=task.id,
        task_id=task.id,
        run_id=run.id,
        project_id=task.project_id,
        sender={"kind": "agent", "id": "cos"},
        recipient={"kind": "agent", "id": agent.name},
        created_at=datetime.now(timezone.utc).isoformat(),
        payload=payload,
    ).model_dump(mode="json")

    packet_path.write_text(
        json.dumps(envelope, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    session.add(
        AgentMessage(
            id=next_id(session, "MSGDB"),
            task_id=task.id,
            run_id=run.id,
            project_id=task.project_id,
            type=MessageType.TASK_ASSIGNED.value,
            direction="cos->agent",
            sender="cos",
            recipient=agent.name,
            payload=envelope,
            correlation_id=task.id,
        )
    )
    session.flush()
    return packet_path, envelope
