import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from context_flow.infrastructure.config import Settings
from context_flow.infrastructure.container import Container

FIXTURE = Path(__file__).parent / "fixtures" / "sample.jsonl"


def build_settings(tmp_path: Path, projects_dir: Path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        db_path=tmp_path / "graph.db",
        log_path=tmp_path / "ingest.log",
        projects_dir=projects_dir,
        model="claude-opus-4-8",
        extractor="keyword",  # no API key needed in tests
        host="127.0.0.1",
        port=8765,
    )


@pytest.fixture
def projects_dir(tmp_path: Path) -> Path:
    d = tmp_path / "projects" / "-proj"
    d.mkdir(parents=True)
    shutil.copy(FIXTURE, d / "sess-1.jsonl")
    shutil.copy(FIXTURE.parent / "sample_with_command.jsonl", d / "sess-cmd.jsonl")
    return tmp_path / "projects"


@pytest.fixture
def container(tmp_path: Path, projects_dir: Path) -> Container:
    return Container(build_settings(tmp_path, projects_dir))
