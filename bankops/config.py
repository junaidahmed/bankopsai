"""Environment-driven settings. Secrets come only from the environment / .env."""
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _clean(value: str) -> str:
    """Drop a trailing '# comment'. `docker run --env-file` keeps it as part of the value."""
    return value.split(" #")[0].split("\t#")[0].strip()


def _env(name: str, default: str = ""):
    return field(default_factory=lambda: _clean(os.getenv(name, default)))


def _int_env(name: str, default: int):
    return field(default_factory=lambda: int(_clean(os.getenv(name, "")) or default))


@dataclass
class Settings:
    api_key: str = _env("BANKOPS_API_KEY")
    llm_provider: str = _env("LLM_PROVIDER", "stub")  # gemini | groq | ollama | stub
    llm_model: str = _env("LLM_MODEL")
    process: str = _env("CREW_PROCESS", "sequential")  # sequential | hierarchical
    sentry_mode: str = _env("SENTRY_MODE", "mock")
    sentry_token: str = _env("SENTRY_AUTH_TOKEN")
    sentry_org: str = _env("SENTRY_ORG")
    sentry_project: str = _env("SENTRY_PROJECT")
    sentry_url: str = _env("SENTRY_URL", "https://sentry.io")
    jira_mode: str = _env("JIRA_MODE", "mock")
    jira_url: str = _env("JIRA_BASE_URL")
    jira_email: str = _env("JIRA_EMAIL")
    jira_token: str = _env("JIRA_API_TOKEN")
    jira_project: str = _env("JIRA_PROJECT_KEY", "OPS")
    jira_sync_seconds: int = _int_env("JIRA_SYNC_SECONDS", 60)  # 0 turns the check off
    jira_import_days: int = _int_env("JIRA_IMPORT_DAYS", 2)
    db_path: str = _env("BANKOPS_DB", "db/bankops.db")
    data_dir: str = _env("BANKOPS_DATA_DIR", "data")
    max_upload_bytes: int = 10 * 1024 * 1024
