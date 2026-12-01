from __future__ import annotations

import json
import shutil
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable

import httpx

from cos.config import Settings


class ProviderError(RuntimeError):
    pass


class ProviderTransport(str, Enum):
    CHAT = "chat"
    OPENCODE_CLI = "opencode-cli"


@dataclass(frozen=True)
class ProviderProfile:
    id: str
    label: str
    transport: ProviderTransport
    default_model: str | None = None
    default_base_url: str | None = None
    key_env: str | None = None
    model_prefixes: tuple[str, ...] = ()
    enabled: bool = True
    note: str = ""


PROFILES: tuple[ProviderProfile, ...] = (
    ProviderProfile(
        id="custom",
        label="OpenAI-compatible endpoint",
        transport=ProviderTransport.CHAT,
        note="Uses COS_MODEL_BASE_URL exactly as supplied.",
    ),
    ProviderProfile(
        id="openai",
        label="OpenAI",
        transport=ProviderTransport.CHAT,
        default_model="gpt-4o-mini",
        default_base_url="https://api.openai.com/v1",
        key_env="COS_MODEL_API_KEY",
    ),
    ProviderProfile(
        id="ollama",
        label="Ollama (local)",
        transport=ProviderTransport.CHAT,
        default_model="qwen2.5-coder",
        default_base_url="http://127.0.0.1:11434/v1",
    ),
    ProviderProfile(
        id="opencode-console",
        label="OpenCode Console (paid inference)",
        transport=ProviderTransport.CHAT,
        default_model="glm-5.3-flash",
        default_base_url="https://opencode.ai/inference",
        key_env="COS_MODEL_API_KEY",
        note="Free-tier chat models are not available through direct inference; use the opencode profile for those.",
    ),
    ProviderProfile(
        id="opencode",
        label="OpenCode CLI (free models)",
        transport=ProviderTransport.OPENCODE_CLI,
        default_model="opencode/big-pickle",
        model_prefixes=("opencode/",),
        note="Uses the local OpenCode CLI so opencode/* free models work without a direct inference key.",
    ),
    ProviderProfile(
        id="claude",
        label="Claude via OpenCode",
        transport=ProviderTransport.OPENCODE_CLI,
        model_prefixes=("anthropic/",),
        enabled=False,
        note="Disabled for now. Connect Claude with `opencode auth login anthropic`, then enable this profile and select a discovered model.",
    ),
    ProviderProfile(
        id="copilot",
        label="GitHub Copilot via OpenCode",
        transport=ProviderTransport.OPENCODE_CLI,
        default_model="github-copilot/gpt-5.3-codex",
        model_prefixes=("github-copilot/", "copilot/"),
        enabled=False,
        note="Disabled for now. Connect Copilot with `opencode auth login`, then enable this profile and confirm the model ID with `cos provider models copilot`.",
    ),
    ProviderProfile(
        id="google",
        label="Google via OpenCode",
        transport=ProviderTransport.OPENCODE_CLI,
        default_model="google/gemini-4-argon",
        model_prefixes=("google/",),
        enabled=False,
        note="Disabled for now. Connect Google with `opencode auth login`, then enable this profile and confirm the model ID with `cos provider models google`.",
    ),
)

_PROFILE_MAP = {profile.id: profile for profile in PROFILES}

# The opencode profile is intentionally a free-model profile. Any model in its
# discovered `opencode/*` namespace is treated as free; the CLI does not expose
# pricing metadata, so deriving from the namespace avoids a duplicate list.
_OPENCODE_FREE_PREFIX = "opencode/"


def is_free_opencode_model(model: str) -> bool:
    return model.startswith(_OPENCODE_FREE_PREFIX)


def get_profile(profile_id: str) -> ProviderProfile:
    profile = _PROFILE_MAP.get(profile_id.strip().lower())
    if profile is None:
        choices = ", ".join(sorted(_PROFILE_MAP))
        raise ProviderError(f"unknown model profile {profile_id!r}; choose one of: {choices}")
    return profile


def require_enabled(profile: ProviderProfile) -> ProviderProfile:
    if not profile.enabled:
        raise ProviderError(
            f"model profile {profile.id!r} is disabled; enable it in "
            "cos.runtime.providers before selecting or running it"
        )
    return profile


@dataclass(frozen=True)
class Completion:
    message: dict[str, Any]
    usage: int = 0


@dataclass(frozen=True)
class ModelCatalog:
    models: tuple[str, ...] = ()
    source: str = "none"
    error: str | None = None


class CompletionClient(ABC):
    """Transport used by ModelRuntime to obtain one assistant message."""

    uses_text_tools = False
    tool_instructions = ""

    @abstractmethod
    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout_ms: int = 120_000,
    ) -> Completion:
        raise NotImplementedError

    def close(self) -> None:
        return None


class ChatCompletionClient(CompletionClient):
    """OpenAI-compatible chat completions transport."""

    def __init__(self, settings: Settings, *, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.model = settings.model_name
        self.api_key = settings.model_api_key
        self.temperature = settings.model_temperature
        self.max_tokens = settings.model_max_tokens
        self.client = client or httpx.Client()
        self._owns_client = client is None

    @staticmethod
    def endpoint(base_url: str) -> str:
        base = base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return f"{base}/chat/completions"
        return f"{base}/v1/chat/completions"

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout_ms: int = 120_000,
    ) -> Completion:
        if not self.settings.model_base_url.strip():
            raise ProviderError(
                "COS_MODEL_BASE_URL is empty; run `cos provider use` or set it explicitly"
            )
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
        endpoint = self.endpoint(self.settings.model_base_url)
        timeout = max(1, timeout_ms) / 1000

        try:
            response = self.client.post(endpoint, headers=headers, json=payload, timeout=timeout)
            if response.status_code >= 400 and tools:
                # Some OpenAI-compatible servers reject function schemas. Fall
                # back to structured JSON so the app still makes progress.
                payload.pop("tools", None)
                response = self.client.post(
                    endpoint, headers=headers, json=payload, timeout=timeout
                )
        except httpx.HTTPError as exc:
            raise ProviderError(f"model API request failed: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text[:400]
            raise ProviderError(f"model API returned {response.status_code}: {detail}")

        try:
            body = response.json()
            message = body["choices"][0]["message"]
            usage = int(body.get("usage", {}).get("total_tokens") or 0)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(f"unexpected model API response: {exc}") from exc
        if not isinstance(message, dict):
            raise ProviderError("model API message must be an object")
        return Completion(message=message, usage=usage)

    def close(self) -> None:
        if self._owns_client:
            self.client.close()


Runner = Callable[..., subprocess.CompletedProcess[str]]


def _opencode_config_body() -> dict[str, Any]:
    # OpenCode runs with all of its own tools denied. The Chief of Staff app
    # owns tool governance, approvals, and audit events; OpenCode is only a
    # model transport here.
    deny_all = [{"action": "*", "resource": "*", "effect": "deny"}]
    return {
        "$schema": "https://opencode.ai/config.json",
        "permissions": deny_all,
        "agents": {"build": {"permissions": deny_all, "steps": 1}},
    }


def ensure_opencode_config(settings: Settings) -> Path:
    settings.ensure_dirs()
    directory = settings.opencode_config_dir
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "opencode.json"
    desired = json.dumps(_opencode_config_body(), indent=2) + "\n"
    if not path.is_file() or path.read_text(encoding="utf-8") != desired:
        path.write_text(desired, encoding="utf-8")
    return path


def extract_json_object(content: str) -> dict[str, Any] | None:
    raw = content.strip()
    raw = raw.removeprefix("```json").removeprefix("```")
    raw = raw.removesuffix("```").strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


class OpenCodeCliClient(CompletionClient):
    """Use `opencode run` as a model transport.

    Free `opencode/*` chat models are only available from inside OpenCode; the
    direct Console inference API returns 403 for them. Running through the CLI
    keeps approval authority in this app while OpenCode supplies the model.
    """

    uses_text_tools = True
    tool_instructions = (
        "TOOL PROTOCOL: OpenCode has no tools in this session. When a scoped tool is "
        'needed, reply with ONLY {"tool_calls":[{"name":"<tool>","arguments":{...}}]}. '
        "A single call may be {\"name\":\"<tool>\",\"arguments\":{...}}. "
        "When finished, reply with ONLY the requested final JSON object. No prose."
    )

    def __init__(
        self,
        settings: Settings,
        *,
        model: str | None = None,
        bin_name: str | None = None,
        prefix: str | None = None,
        runner: Runner | None = None,
    ) -> None:
        self.settings = settings
        self.bin_name = bin_name or settings.opencode_bin
        self.prefix = prefix or ""
        self.model = self._normalize_model(model or settings.model_name)
        self._runner = runner or subprocess.run

    def _normalize_model(self, model: str) -> str:
        value = model.strip()
        if not value:
            raise ProviderError("COS_MODEL_NAME is required for the OpenCode CLI profile")
        if "/" not in value and self.prefix:
            return f"{self.prefix}{value}"
        return value

    @staticmethod
    def _render_tool(tool: dict[str, Any]) -> str:
        function = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = str(function.get("name") or "unknown")
        description = str(function.get("description") or "").strip()
        parameters = function.get("parameters")
        schema = json.dumps(parameters, separators=(",", ":")) if parameters else "{}"
        return f"- {name}: {description} arguments={schema}"

    def _render_messages(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
    ) -> str:
        blocks = [
            "You are a JSON-only protocol responder for the Chief of Staff app. "
            "Do not use OpenCode tools; all OpenCode permissions are denied."
        ]
        if tools:
            blocks.append(self.tool_instructions)
            blocks.append("AVAILABLE SCOPED TOOLS:\n" + "\n".join(self._render_tool(t) for t in tools))
        for message in messages:
            role = str(message.get("role") or "user")
            content = message.get("content")
            if isinstance(content, str) and content.strip():
                blocks.append(f"{role.upper()}:\n{content}")
            calls = message.get("tool_calls") or []
            for call in calls:
                function = call.get("function") if isinstance(call, dict) else None
                if isinstance(function, dict):
                    blocks.append(
                        f"ASSISTANT TOOL CALL: {function.get('name')} {function.get('arguments')}"
                    )
        blocks.append("Return exactly one valid JSON object and nothing else.")
        return "\n\n".join(blocks)

    @staticmethod
    def _extract_json(content: str) -> dict[str, Any] | None:
        return extract_json_object(content)

    def _parse_response(self, content: str) -> tuple[dict[str, Any], int]:
        data = self._extract_json(content)
        if data is None:
            return {"role": "assistant", "content": content}, 0

        calls = data.get("tool_calls")
        if isinstance(calls, list):
            parsed = [item for item in calls if isinstance(item, dict)]
            if parsed:
                tool_calls = []
                for index, item in enumerate(parsed):
                    arguments = item.get("arguments") or {}
                    if not isinstance(arguments, dict):
                        arguments = {}
                    tool_calls.append(
                        {
                            "id": str(item.get("id") or f"call-{index}"),
                            "type": "function",
                            "function": {
                                "name": str(item.get("name") or ""),
                                "arguments": json.dumps(arguments),
                            },
                        }
                    )
                return {"role": "assistant", "content": None, "tool_calls": tool_calls}, 0
        if isinstance(data.get("name"), str) and "arguments" in data:
            arguments = data.get("arguments") or {}
            if not isinstance(arguments, dict):
                arguments = {}
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call-0",
                        "type": "function",
                        "function": {
                            "name": data["name"],
                            "arguments": json.dumps(arguments),
                        },
                    }
                ],
            }, 0
        return {"role": "assistant", "content": content}, 0

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout_ms: int = 120_000,
    ) -> Completion:
        binary = shutil.which(self.bin_name)
        if binary is None:
            raise ProviderError(
                f"OpenCode binary {self.bin_name!r} was not found on PATH. "
                "Install OpenCode or use a chat profile such as `cos provider use openai`."
            )
        cwd = ensure_opencode_config(self.settings).parent
        prompt = self._render_messages(messages, tools)
        command = [
            binary,
            "run",
            "--model",
            self.model,
            "--format",
            "json",
            "--title",
            "cos-protocol",
            "--archived",
        ]
        try:
            result = self._runner(
                command,
                input=prompt,
                capture_output=True,
                text=True,
                cwd=cwd,
                timeout=max(1, timeout_ms) / 1000,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProviderError(f"OpenCode CLI request failed: {exc}") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[-400:]
            raise ProviderError(f"OpenCode CLI returned {result.returncode}: {detail}")

        parts: list[str] = []
        usage = 0
        error = ""
        for line in (result.stdout or "").splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            event_type = event.get("type")
            part = event.get("part") if isinstance(event.get("part"), dict) else {}
            if event_type == "text" and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif event_type == "error":
                error = str((event.get("error") or {}).get("message") or "unknown error")
            elif event_type == "step_finish":
                tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
                for key in ("input", "output", "reasoning"):
                    try:
                        usage += int(tokens.get(key) or 0)
                    except (TypeError, ValueError):
                        continue
        if error:
            raise ProviderError(f"OpenCode CLI model error: {error}")
        content = "".join(parts).strip()
        if not content:
            raise ProviderError("OpenCode CLI returned no text content")
        message, parsed_usage = self._parse_response(content)
        return Completion(message=message, usage=usage or parsed_usage)


def build_completion_client(
    settings: Settings, *, allow_disabled: bool = False
) -> CompletionClient:
    profile = get_profile(settings.model_profile)
    if not allow_disabled:
        require_enabled(profile)
    if profile.transport == ProviderTransport.OPENCODE_CLI:
        prefix = profile.model_prefixes[0] if profile.model_prefixes else ""
        return OpenCodeCliClient(settings, prefix=prefix)
    return ChatCompletionClient(settings)


def list_opencode_models(
    *,
    profile: ProviderProfile,
    opencode_bin: str,
    timeout_ms: int = 120_000,
    runner: Runner | None = None,
    all_models: bool = False,
) -> list[str]:
    if profile.transport != ProviderTransport.OPENCODE_CLI:
        return []
    binary = shutil.which(opencode_bin)
    if binary is None:
        raise ProviderError(f"OpenCode binary {opencode_bin!r} was not found on PATH")
    runner = runner or subprocess.run
    try:
        result = runner(
            [binary, "models"],
            capture_output=True,
            text=True,
            timeout=max(1, timeout_ms) / 1000,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProviderError(f"could not list OpenCode models: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[-400:]
        raise ProviderError(f"opencode models failed: {detail}")
    models = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    if profile.model_prefixes and not all_models:
        models = [m for m in models if m.startswith(profile.model_prefixes)]
    return sorted(set(models))


def get_model_catalog(
    *,
    profile: ProviderProfile,
    opencode_bin: str,
    timeout_ms: int = 120_000,
    runner: Runner | None = None,
    all_models: bool = False,
) -> ModelCatalog:
    if profile.transport != ProviderTransport.OPENCODE_CLI:
        return ModelCatalog(source="none")
    try:
        models = list_opencode_models(
            profile=profile,
            opencode_bin=opencode_bin,
            timeout_ms=timeout_ms,
            runner=runner,
            all_models=all_models,
        )
    except ProviderError as exc:
        return ModelCatalog(source="opencode-cli", error=str(exc))
    return ModelCatalog(models=tuple(models), source="opencode-cli")
