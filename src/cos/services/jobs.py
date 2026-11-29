from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cos.config import Settings


@dataclass
class JobRecord:
    id: str
    kind: str
    status: str = "queued"
    project_id: str | None = None
    task_ids: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    result: dict[str, Any] | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "project_id": self.project_id,
            "task_ids": self.task_ids,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "result": self.result,
            "error": self.error,
        }


class JobManager:
    """Small local job registry for background orchestration actions."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self._jobs: dict[str, JobRecord] = {}
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cos-job")

    def configure(self, settings: Settings) -> None:
        self.settings = settings

    def _path(self) -> Path | None:
        if self.settings is None:
            return None
        self.settings.ensure_dirs()
        return self.settings.tool_runs_dir / "jobs.json"

    def _persist(self) -> None:
        path = self._path()
        if path is None:
            return
        payload = {job_id: job.as_dict() for job_id, job in self._jobs.items()}
        path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def submit(
        self,
        kind: str,
        runner: Callable[[], dict[str, Any]],
        *,
        project_id: str | None = None,
        task_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        job = JobRecord(
            id=f"JOB-{uuid.uuid4().hex[:10]}",
            kind=kind,
            project_id=project_id,
            task_ids=list(task_ids or []),
        )
        with self._lock:
            self._jobs[job.id] = job
            self._persist()
        self._executor.submit(self._execute, job.id, runner)
        return job.as_dict()

    def _execute(self, job_id: str, runner: Callable[[], dict[str, Any]]) -> None:
        with self._lock:
            job = self._jobs[job_id]
            job.status = "running"
            job.updated_at = datetime.now(timezone.utc).isoformat()
            self._persist()
        try:
            result = runner()
        except Exception as exc:  # job failures are surfaced through /jobs
            with self._lock:
                job.status = "failed"
                job.error = str(exc)[:1000]
                job.updated_at = datetime.now(timezone.utc).isoformat()
                self._persist()
            return
        with self._lock:
            job.status = "succeeded"
            job.result = result
            job.updated_at = datetime.now(timezone.utc).isoformat()
            self._persist()

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.as_dict() if job else None

    def list(self, *, project_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [job.as_dict() for job in self._jobs.values()]
        if project_id:
            jobs = [job for job in jobs if job["project_id"] == project_id]
        return sorted(jobs, key=lambda item: item["created_at"], reverse=True)
