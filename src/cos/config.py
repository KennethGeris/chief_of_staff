from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Local runtime configuration. Override with COS_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="COS_", env_file=".env", extra="ignore"
    )

    root: Path = Field(default_factory=lambda: _REPO_ROOT)
    state_dir: Path = Field(default_factory=lambda: _REPO_ROOT / "state")
    # Nested path avoids stale Docker Desktop bind-mount handles on Windows.
    db_path: Path = Field(
        default_factory=lambda: _REPO_ROOT / "state" / "db" / "cos.db"
    )
    herdr_bin: str = "herdr"
    default_agent_kind: str = "opencode"
    agent_timeout_ms: int = 120_000

    def ensure_dirs(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "messages").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "results").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "briefings").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "memory").mkdir(parents=True, exist_ok=True)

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
