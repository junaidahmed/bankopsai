"""Run one scenario end to end:  python -m bankops.cli data/scenarios/sql_deadlock"""
import json
import sys
from pathlib import Path

from .config import Settings
from .integrations import MockJiraClient, make_sentry
from .orchestrator import investigate


def main():
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "data/scenarios/sql_deadlock")
    s = Settings()
    result = investigate(
        (folder / "description.txt").read_text(), (folder / "app.log").read_text(), "app.log",
        settings=s, sentry=make_sentry(s, json.loads((folder / "sentry.json").read_text())),
        jira=MockJiraClient())
    print(json.dumps({k: result[k] for k in ("report", "jira", "metrics", "mode")}, indent=2))


if __name__ == "__main__":
    main()
