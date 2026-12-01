from __future__ import annotations

import os

import pytest

from cos.config import Settings
from cos.runtime.providers import (
    build_completion_client,
    extract_json_object,
    get_profile,
)


@pytest.mark.live
@pytest.mark.skipif(
    not os.environ.get("COS_LIVE_TESTS"),
    reason="set COS_LIVE_TESTS=1 to run live provider probes",
)
def test_live_provider_probe_returns_json() -> None:
    profile = get_profile(os.environ.get("COS_LIVE_PROFILE", "opencode"))
    if not profile.enabled:
        pytest.skip(f"profile {profile.id} is disabled")
    model = os.environ.get("COS_LIVE_MODEL") or profile.default_model
    assert model, f"profile {profile.id} requires COS_LIVE_MODEL"

    settings = Settings().model_copy(
        update={
            "runtime": "model",
            "model_profile": profile.id,
            "model_name": model,
        }
    )
    client = build_completion_client(settings)
    try:
        completion = client.complete(
            [
                {
                    "role": "system",
                    "content": "Reply with exactly one JSON object and nothing else.",
                },
                {"role": "user", "content": 'Return {"ok": true} as JSON.'},
            ],
            tools=None,
            timeout_ms=settings.agent_timeout_ms,
        )
    finally:
        client.close()

    content = completion.message.get("content")
    assert isinstance(content, str) and content.strip()
    assert extract_json_object(content) is not None
