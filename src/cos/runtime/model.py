from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

from cos.config import Settings
from cos.runtime.base import (
    AgentInfo,
    PromptResult,
    PaneInfo,
    RuntimePort,
    WorkspaceInfo,
)
from cos.schemas.pm import PMPlan
from cos.schemas.task import TaskResult


class ModelRuntimeError(RuntimeError):
    pass


class ModelRuntime(RuntimePort):
    """Run agents through an OpenAI-compatible chat completions API.

    This is an in-process transport: there are no panes and no shell tools.
    The model receives the existing validated task/PM packet and must return a
    JSON document that is validated before it is written to the result path.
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
    def _extract_json(content: str) -> dict:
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

    def workspace_create(self, cwd: Path, label: str) -> WorkspaceInfo:
        return WorkspaceInfo(f"model-{label}", "model", "model")

    def pane_split(self, pane_id: str, direction: str = "right") -> PaneInfo:
        return PaneInfo("model")

    def agent_start(self, name: str, kind: str, pane_id: str) -> AgentInfo:
        info = AgentInfo(name=name, pane_id="model", status="idle", session_ref=f"model:{self.model}")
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

        system = (
            f"You are the Chief of Staff agent '{name}'. You run in-process with "
            "no shell, filesystem, or deployment tools. Analyze the JSON packet "
            "and return ONLY a JSON object matching the supplied schema. No prose, "
            "no markdown. Use the exact task_id from the packet. Never claim file "
            "changes, deployments, or external communications that are not in the "
            "packet. validation_performed must be a non-empty list of strings."
        )
        user = (
            f"OUTPUT SCHEMA:\n{self._schema_for(kind)}\n\n"
            f"PACKET:\n{json.dumps(packet, indent=2, ensure_ascii=False)}"
        )
        payload: dict[str, object] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.temperature,
            "stream": False,
        }
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            response = self.client.post(
                self._endpoint(self.settings.model_base_url),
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
            content = response.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ModelRuntimeError(f"unexpected model API response: {exc}") from exc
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
        return PromptResult(accepted=True, status="idle")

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
