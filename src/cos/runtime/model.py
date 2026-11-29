from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from cos.config import Settings
from cos.db.models import Artifact, Project
from cos.runtime.base import (
    AgentInfo,
    PromptResult,
    PaneInfo,
    RuntimePort,
    WorkspaceInfo,
)
from cos.runtime.tools import TOOL_SCHEMAS, WorkspaceTools
from cos.schemas.pm import PMPlan
from cos.schemas.task import TaskResult


class ModelRuntimeError(RuntimeError):
    pass


class ModelRuntime(RuntimePort):
    """Run agents through an OpenAI-compatible chat completions API.

    Without task context this is a structured-response transport. With task
    context it becomes a tool-using in-process runtime: the model can inspect
    the registered project, propose scoped writes/commands, pause for human
    approval, and resume the same conversation after a decision.
    """

    persistent_refs = False
    auto_collect = True

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.model = settings.model_name
        self.api_key = settings.model_api_key
        self.temperature = settings.model_temperature
        self.max_tokens = settings.model_max_tokens
        self.client = client or httpx.Client()
        self._owns_client = client is None
        self.agents: dict[str, AgentInfo] = {}
        self._context: dict[str, Any] = {}

    @staticmethod
    def _endpoint(base_url: str) -> str:
        base = base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return f"{base}/chat/completions"
        return f"{base}/v1/chat/completions"

    @staticmethod
    def _prompt_paths(text: str) -> tuple[Path, Path]:
        packet = re.search(r"^(?:TASK_PACKET_PATH|PACKET_PATH):\s*(.+)$", text, re.M)
        result = re.search(r"^(?:RESULT_PATH|PLAN_PATH):\s*(.+)$", text, re.M)
        if packet is None or result is None:
            candidates = re.findall(r"[^\s]+\.json", text)
            if len(candidates) < 2:
                raise ModelRuntimeError(
                    "model prompt must include TASK_PACKET_PATH and RESULT_PATH markers"
                )
            packet = packet or re.search(re.escape(candidates[0]), text)
            result = result or re.search(re.escape(candidates[-1]), text)
        if packet is None or result is None:  # pragma: no cover - defensive
            raise ModelRuntimeError("could not resolve model prompt paths")
        return Path(packet.group(1).strip()), Path(result.group(1).strip())

    @staticmethod
    def _extract_json(content: str) -> dict[str, Any]:
        raw = content.strip()
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        start = raw.find("{")
        end = raw.rfind("}")
        if start < 0 or end <= start:
            raise ModelRuntimeError("model response did not contain a JSON object")
        try:
            data = json.loads(raw[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ModelRuntimeError(f"model response is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ModelRuntimeError("model response JSON must be an object")
        return data

    @staticmethod
    def _schema_for(kind: str) -> str:
        schema_model = TaskResult if kind == "TASK_ASSIGNMENT" else PMPlan
        return json.dumps(schema_model.model_json_schema(), indent=2)

    def bind_context(self, **context: object) -> None:
        self._context = dict(context)

    # ------------------------------------------------------------------
    # HTTP transport
    # ------------------------------------------------------------------

    def _complete(
        self,
        messages: list[dict[str, Any]],
        *,
        timeout_ms: int,
        tools: list[dict[str, Any]] | None = None,
    ) -> tuple[dict[str, Any], int]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        endpoint = self._endpoint(self.settings.model_base_url)

        try:
            response = self.client.post(
                endpoint, headers=headers, json=payload, timeout=max(1, timeout_ms) / 1000
            )
            if response.status_code >= 400 and tools:
                # Some OpenAI-compatible servers reject function schemas. Fall
                # back to structured JSON so the app still makes progress.
                payload.pop("tools", None)
                response = self.client.post(
                    endpoint,
                    headers=headers,
                    json=payload,
                    timeout=max(1, timeout_ms) / 1000,
                )
        except httpx.HTTPError as exc:
            raise ModelRuntimeError(f"model API request failed: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text[:400]
            raise ModelRuntimeError(f"model API returned {response.status_code}: {detail}")

        try:
            body = response.json()
            message = body["choices"][0]["message"]
            usage = int(body.get("usage", {}).get("total_tokens") or 0)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ModelRuntimeError(f"unexpected model API response: {exc}") from exc
        if not isinstance(message, dict):
            raise ModelRuntimeError("model API message must be an object")
        return message, usage

    # ------------------------------------------------------------------
    # Tool run state
    # ------------------------------------------------------------------

    def _run_id(self) -> str:
        run = self._context.get("run")
        return str(getattr(run, "id", "") or "")

    def _state_path(self, run_id: str | None = None) -> Path:
        return self.settings.tool_runs_dir / f"{run_id or self._run_id()}.json"

    def _save_state(self, state: dict[str, Any]) -> None:
        self.settings.ensure_dirs()
        path = self._state_path(str(state["run_id"]))
        path.write_text(
            json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def _clear_state(self, run_id: str | None = None) -> None:
        self._state_path(run_id).unlink(missing_ok=True)

    def _load_state(self, run_id: str) -> dict[str, Any] | None:
        path = self._state_path(run_id)
        if not path.is_file():
            return None
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return state if isinstance(state, dict) else None

    def _workspace_tools(self) -> WorkspaceTools | None:
        if not self.settings.model_tools_enabled or not self._context:
            return None
        session = self._context.get("session")
        task = self._context.get("task")
        run = self._context.get("run")
        agent = self._context.get("agent")
        if session is None or task is None or run is None or agent is None:
            return None
        project = session.get(Project, task.project_id)
        if project is None:
            raise ModelRuntimeError(f"project not found for {task.id}")
        from cos.runtime.tools import resolve_workspace_root

        root = resolve_workspace_root(self.settings, project)
        return WorkspaceTools(
            session,
            self.settings,
            task=task,
            run=run,
            agent_name=str(self._context.get("agent_name") or agent.name),
            root=root,
        )

    @staticmethod
    def _tool_calls(message: dict[str, Any]) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []
        for item in message.get("tool_calls") or []:
            if not isinstance(item, dict):
                continue
            function = item.get("function")
            if not isinstance(function, dict):
                continue
            calls.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": str(function.get("name") or ""),
                    "arguments": function.get("arguments") or "{}",
                }
            )
        return calls

    @staticmethod
    def _tool_arguments(call: dict[str, Any]) -> dict[str, Any]:
        raw = call["arguments"]
        if isinstance(raw, dict):
            return raw
        try:
            parsed = json.loads(raw or "{}")
        except json.JSONDecodeError as exc:
            raise ModelRuntimeError(f"invalid tool arguments: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ModelRuntimeError("tool arguments must be a JSON object")
        return parsed

    def _apply_tools(
        self,
        tools: WorkspaceTools,
        calls: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        *,
        state: dict[str, Any],
    ) -> PromptResult | None:
        tool_messages: list[dict[str, Any]] = []
        for index, call in enumerate(calls):
            try:
                arguments = self._tool_arguments(call)
                outcome = tools.dispatch(call["name"], arguments)
            except ModelRuntimeError as exc:
                outcome_output = str(exc)
                outcome = None
            else:
                outcome_output = outcome.output

            if outcome is not None and outcome.pending:
                pending_state = {
                    **state,
                    "status": "awaiting_approval",
                    "messages": [*messages, *tool_messages],
                    "pending_tool_calls": calls[index:],
                    "approval_id": outcome.approval_id,
                }
                self._save_state(pending_state)
                return PromptResult(
                    accepted=True,
                    status="awaiting_approval",
                    pending=True,
                    approval_id=outcome.approval_id,
                    tokens=int(state.get("tokens") or 0),
                )

            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id") or f"call-{index}",
                    "name": call["name"],
                    "content": outcome_output,
                }
            )
        messages.extend(tool_messages)
        state["pending_tool_calls"] = []
        state["status"] = "running"
        return None

    def _finalize(
        self,
        content: str,
        packet: dict[str, Any],
        result_path: Path,
        *,
        state: dict[str, Any],
        tools: WorkspaceTools | None,
    ) -> PromptResult:
        data = self._extract_json(content)
        data["task_id"] = packet.get("task_id") or data.get("task_id")
        if tools is not None:
            changed = tools.session.scalars(
                select(Artifact.path).where(
                    (Artifact.task_id == tools.task.id)
                    & (Artifact.kind.in_(["tool-write", "tool-patch"]))
                )
            ).all()
            if changed:
                data["files_changed"] = sorted(set(changed))
        validated = TaskResult.model_validate(data)
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(
            json.dumps(validated.model_dump(mode="json"), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        self._clear_state(str(state.get("run_id") or self._run_id()))
        return PromptResult(
            accepted=True,
            status="idle",
            tokens=int(state.get("tokens") or 0),
        )

    def _system_prompt(self, name: str, *, tools: bool) -> str:
        if tools:
            return (
                f"You are the Chief of Staff agent '{name}'. You run in-process against "
                "one registered project. Use the supplied tools to inspect the project "
                "before making claims. Read-only tools are allowed. Writes and commands "
                "require human approval; if a tool says approval_required, stop and let "
                "the orchestrator pause the run. Never touch .git, secrets, or files "
                "outside the project. When finished, reply ONLY with a JSON object "
                "matching the supplied task_result.v1 schema. Base what_was_completed, "
                "files_changed, and validation_performed on actual tool results. "
                "validation_performed must be a non-empty list of strings."
            )
        return (
            f"You are the Chief of Staff agent '{name}'. You run in-process with "
            "no shell, filesystem, or deployment tools. Analyze the JSON packet "
            "and return ONLY a JSON object matching the supplied schema. No prose, "
            "no markdown. Use the exact task_id from the packet. Never claim file "
            "changes, deployments, or external communications that are not in the "
            "packet. validation_performed must be a non-empty list of strings."
        )

    def _initial_messages(
        self,
        name: str,
        kind: str,
        packet: dict[str, Any],
        *,
        tools: bool,
    ) -> list[dict[str, Any]]:
        user = (
            f"OUTPUT SCHEMA:\n{self._schema_for(kind)}\n\n"
            f"PACKET:\n{json.dumps(packet, indent=2, ensure_ascii=False)}"
        )
        return [
            {"role": "system", "content": self._system_prompt(name, tools=tools)},
            {"role": "user", "content": user},
        ]

    def _run_structured(
        self,
        name: str,
        packet: dict[str, Any],
        result_path: Path,
        kind: str,
        timeout_ms: int,
    ) -> PromptResult:
        messages = self._initial_messages(name, kind, packet, tools=False)
        message, tokens = self._complete(messages, timeout_ms=timeout_ms)
        content = message.get("content")
        if not isinstance(content, str):
            raise ModelRuntimeError("model API response content must be a string")
        data = self._extract_json(content)
        data["task_id"] = packet.get("task_id") or data.get("task_id")
        validated = (
            TaskResult.model_validate(data)
            if kind == "TASK_ASSIGNMENT"
            else PMPlan.model_validate(data)
        )
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(
            json.dumps(validated.model_dump(mode="json"), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        info = self.agents.get(name, AgentInfo(name, "model", "idle"))
        self.agents[name] = AgentInfo(info.name, "model", "idle", info.session_ref)
        return PromptResult(accepted=True, status="idle", tokens=tokens)

    def _run_with_tools(
        self,
        name: str,
        packet: dict[str, Any],
        result_path: Path,
        state: dict[str, Any],
        timeout_ms: int,
    ) -> PromptResult:
        tools = self._workspace_tools()
        if tools is None:
            return self._run_structured(name, packet, result_path, "TASK_ASSIGNMENT", timeout_ms)

        messages = list(state.get("messages") or [])
        if not messages:
            messages = self._initial_messages(
                name, "TASK_ASSIGNMENT", packet, tools=True
            )
        round_number = int(state.get("round") or 0)
        tokens = int(state.get("tokens") or 0)
        pending_calls = list(state.get("pending_tool_calls") or [])
        state = {
            "schema": "tool-run.v1",
            "run_id": self._run_id(),
            "task_id": packet.get("task_id"),
            "agent_name": name,
            "result_path": str(result_path),
            "packet_path": str(self._context.get("packet_path") or str(state.get("packet_path") or "")),
            "messages": messages,
            "round": round_number,
            "tokens": tokens,
            "pending_tool_calls": pending_calls,
            "status": "running",
        }

        if pending_calls:
            paused = self._apply_tools(tools, pending_calls, messages, state=state)
            if paused is not None:
                return paused
            self._save_state(state)

        max_rounds = max(1, self.settings.model_tool_rounds)
        while round_number < max_rounds:
            message, usage = self._complete(
                messages, timeout_ms=timeout_ms, tools=TOOL_SCHEMAS
            )
            tokens += usage
            messages.append(message)
            state["messages"] = messages
            state["tokens"] = tokens
            round_number += 1
            state["round"] = round_number

            calls = self._tool_calls(message)
            if calls:
                paused = self._apply_tools(tools, calls, messages, state=state)
                if paused is not None:
                    return paused
                self._save_state(state)
                continue

            content = message.get("content")
            if isinstance(content, str) and content.strip():
                return self._finalize(
                    content, packet, result_path, state=state, tools=tools
                )

            messages.append(
                {
                    "role": "user",
                    "content": "Return the final task_result.v1 JSON object now.",
                }
            )
            self._save_state(state)

        raise ModelRuntimeError(
            f"tool loop reached {max_rounds} rounds without a final result"
        )

    # ------------------------------------------------------------------
    # RuntimePort
    # ------------------------------------------------------------------

    def workspace_create(self, cwd: Path, label: str) -> WorkspaceInfo:
        return WorkspaceInfo(f"model-{label}", "model", "model")

    def pane_split(self, pane_id: str, direction: str = "right") -> PaneInfo:
        return PaneInfo("model")

    def agent_start(self, name: str, kind: str, pane_id: str) -> AgentInfo:
        info = AgentInfo(
            name=name, pane_id="model", status="idle", session_ref=f"model:{self.model}"
        )
        self.agents[name] = info
        return info

    def agent_prompt(
        self,
        name: str,
        text: str,
        *,
        wait: bool = True,
        timeout_ms: int = 120_000,
    ) -> PromptResult:
        packet_path, result_path = self._prompt_paths(text)
        try:
            packet = json.loads(packet_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ModelRuntimeError(f"could not read model packet: {exc}") from exc

        kind = str(packet.get("type") or "")
        if kind not in {"TASK_ASSIGNMENT", "PM_PLAN_REQUEST"}:
            raise ModelRuntimeError(f"unsupported model packet type: {kind}")

        use_tools = (
            kind == "TASK_ASSIGNMENT"
            and self.settings.model_tools_enabled
            and bool(self._context)
        )
        if not use_tools:
            return self._run_structured(name, packet, result_path, kind, timeout_ms)

        self._context["packet_path"] = str(packet_path)
        self._clear_state(self._run_id())
        state: dict[str, Any] = {
            "schema": "tool-run.v1",
            "run_id": self._run_id(),
            "task_id": packet.get("task_id"),
            "agent_name": name,
            "result_path": str(result_path),
            "packet_path": str(packet_path),
            "messages": [],
            "round": 0,
            "tokens": 0,
            "pending_tool_calls": [],
            "status": "running",
        }
        result = self._run_with_tools(name, packet, result_path, state, timeout_ms)
        info = self.agents.get(name, AgentInfo(name, "model", "idle"))
        self.agents[name] = AgentInfo(
            info.name, "model", "blocked" if result.pending else "idle", info.session_ref
        )
        return result

    def resume_agent(
        self,
        name: str,
        run_id: str,
        approval_id: str | None = None,
        *,
        timeout_ms: int = 120_000,
    ) -> PromptResult:
        state = self._load_state(run_id)
        if state is None:
            raise ModelRuntimeError(f"no paused tool run for {run_id}")
        packet_path = Path(str(state.get("packet_path") or ""))
        result_path = Path(str(state.get("result_path") or ""))
        if not packet_path.is_file():
            raise ModelRuntimeError(f"task packet is missing: {packet_path}")
        try:
            packet = json.loads(packet_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ModelRuntimeError(f"could not read model packet: {exc}") from exc
        state["status"] = "resuming"
        state["approval_id"] = approval_id
        self._save_state(state)
        result = self._run_with_tools(name, packet, result_path, state, timeout_ms)
        info = self.agents.get(name, AgentInfo(name, "model", "idle"))
        self.agents[name] = AgentInfo(
            info.name, "model", "blocked" if result.pending else "idle", info.session_ref
        )
        return result

    def agent_get(self, name: str) -> AgentInfo:
        return self.agents.get(name, AgentInfo(name, "model", "idle"))

    def agent_wait(
        self,
        name: str,
        *,
        until: tuple[str, ...] = ("idle", "done", "blocked"),
        timeout_ms: int = 120_000,
    ) -> AgentInfo:
        return self.agent_get(name)

    def notification_show(self, title: str, body: str = "") -> None:
        return None

    def worktree_create(self, cwd: Path, branch: str) -> WorkspaceInfo:
        return WorkspaceInfo("model-worktree", "model", "model")

    def close(self) -> None:
        if self._owns_client:
            self.client.close()
