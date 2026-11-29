from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Local runtime configuration. Override with COS_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="COS_", env_file=(".env", ".env.local"), extra="ignore"
    )

    root: Path = Field(default_factory=lambda: _REPO_ROOT)
    state_dir: Path = Field(default_factory=lambda: _REPO_ROOT / "state")
    # Nested path avoids stale Docker Desktop bind-mount handles on Windows.
    db_path: Path = Field(
        default_factory=lambda: _REPO_ROOT / "state" / "db" / "cos.db"
    )
    # Runtime selection: auto uses Herdr when inside a managed pane, otherwise
    # a deterministic fake. Set "model" to run agents through a model API.
    runtime: str = "auto"
    herdr_bin: str = "herdr"
    default_agent_kind: str = "opencode"
    agent_timeout_ms: int = 120_000

    # Model provider settings. Profiles select the transport; COS_MODEL_API_KEY
    # is never written to the database, events, or logs.
    model_profile: str = "custom"
    model_base_url: str = "http://127.0.0.1:11434/v1"
    model_name: str = "qwen2.5-coder"
    model_api_key: str | None = None
    model_temperature: float = 0.0
    model_max_tokens: int | None = None
    opencode_bin: str = "opencode"

    # Tool-using in-app runtime. Read-only tools are always available; writes
    # and commands require human approval through the normal governance rules.
    model_tools_enabled: bool = True
    model_tool_rounds: int = 6
    model_command_allowlist: str = "pytest -q,python -m pytest -q,uv run pytest -q"
    model_command_timeout_ms: int = 120_000
    model_max_file_chars: int = 12_000

    def ensure_dirs(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "messages").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "results").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "briefings").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "memory").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "evaluation").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "proposals").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "tool_runs").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "opencode").mkdir(parents=True, exist_ok=True)

    @property
    def messages_dir(self) -> Path:
        return self.state_dir / "messages"

    @property
    def results_dir(self) -> Path:
        return self.state_dir / "results"

    @property
    def briefings_dir(self) -> Path:
        return self.state_dir / "briefings"

    @property
    def memory_dir(self) -> Path:
        return self.state_dir / "memory"

    @property
    def evaluation_dir(self) -> Path:
        return self.state_dir / "evaluation"

    @property
    def proposals_dir(self) -> Path:
        return self.state_dir / "proposals"

    @property
    def tool_runs_dir(self) -> Path:
        return self.state_dir / "tool_runs"

    @property
    def opencode_config_dir(self) -> Path:
        return self.state_dir / "opencode"

    @property
    def command_allowlist(self) -> list[str]:
        return [
            item.strip()
            for item in self.model_command_allowlist.split(",")
            if item.strip()
        ]
