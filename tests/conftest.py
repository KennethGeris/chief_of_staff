from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from cos.config import Settings
from cos.db.session import init_db, make_engine, make_session_factory
from cos.runtime.fake import FakeRuntime
from cos.services.orchestrator import register_project


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    cfg = Settings(
        root=tmp_path,
        state_dir=tmp_path / "state",
        db_path=tmp_path / "state" / "cos.db",
        # Neutral defaults keep tests independent of a host .env.local that may
        # select a live provider for local development.
        runtime="auto",
        model_profile="custom",
        model_name="qwen2.5-coder",
        model_base_url="http://127.0.0.1:11434/v1",
    )
    cfg.ensure_dirs()
    return cfg


@pytest.fixture
def engine(settings: Settings) -> Engine:
    engine = make_engine(settings.db_path)
    init_db(engine)
    return engine


@pytest.fixture
def factory(engine: Engine) -> sessionmaker[Session]:
    return make_session_factory(engine)


@pytest.fixture
def session(factory: sessionmaker[Session]) -> Session:
    with factory() as session:
        yield session


@pytest.fixture
def runtime() -> FakeRuntime:
    return FakeRuntime()


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    path = tmp_path / "pilot-project"
    path.mkdir()
    return path


@pytest.fixture
def project(session: Session, settings: Settings, runtime: FakeRuntime, project_dir: Path):
    return register_project(
        session,
        name="Platoric",
        cwd=project_dir,
        settings=settings,
        runtime=runtime,
    )
