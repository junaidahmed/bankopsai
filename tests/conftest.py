import json
import os
from pathlib import Path

import pytest

os.environ.update(CREWAI_DISABLE_TELEMETRY="true", CREWAI_TRACING_ENABLED="false",
                  OTEL_SDK_DISABLED="true")

from bankops.config import Settings  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "data" / "scenarios" / "sql_deadlock"


@pytest.fixture
def settings(tmp_path):
    return Settings(api_key="test-key", llm_provider="stub", process="sequential",
                    sentry_mode="mock", jira_mode="mock", db_path=str(tmp_path / "t.db"),
                    data_dir=str(ROOT / "data"))


@pytest.fixture
def scenario():
    return {
        "description": (SCENARIO / "description.txt").read_text(),
        "log": (SCENARIO / "app.log").read_text(),
        "sentry": json.loads((SCENARIO / "sentry.json").read_text()),
    }
