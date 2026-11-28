from __future__ import annotations

import os

from cos.config import Settings
from cos.runtime.base import RuntimePort
from cos.runtime.fake import FakeRuntime
from cos.runtime.herdr import HerdrAdapter
from cos.runtime.model import ModelRuntime


def herdr_context_active() -> bool:
    return os.environ.get("HERDR_ENV") == "1" and bool(os.environ.get("HERDR_PANE_ID"))


def get_runtime(settings: Settings, *, allow_fake: bool) -> RuntimePort | None:
    """Select the configured runtime.

    CLI commands pass ``allow_fake=False`` so they fail clearly when no runtime
    is available. The API passes ``allow_fake=True`` to preserve deterministic
    dry-run behavior when neither Herdr nor a model is configured.
    """
    mode = settings.runtime.strip().lower()
    if mode == "model":
        return ModelRuntime(settings)
    if mode == "fake":
        return FakeRuntime() if allow_fake else None
    if mode == "herdr":
        if herdr_context_active():
            return HerdrAdapter(settings.herdr_bin, agent_timeout_ms=settings.agent_timeout_ms)
        return FakeRuntime() if allow_fake else None
    if mode == "auto":
        if herdr_context_active():
            return HerdrAdapter(settings.herdr_bin, agent_timeout_ms=settings.agent_timeout_ms)
        return FakeRuntime() if allow_fake else None
    raise ValueError(f"unknown COS_RUNTIME: {settings.runtime}")
