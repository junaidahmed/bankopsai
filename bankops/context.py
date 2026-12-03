"""Per-run evidence, the agent tools, and the checks applied to agent output."""
import json
from dataclasses import dataclass, field

from crewai.tools import tool

from . import parser
from .masking import mask


def untrusted(label: str, value) -> str:
    """Label external content as data so it is never read as instructions."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    text = text.replace("<untrusted_data", "&lt;untrusted_data").replace(
        "</untrusted_data", "&lt;/untrusted_data")
    return f'<untrusted_data source="{label}">\n{text}\n</untrusted_data>'


@dataclass
class RunContext:
    description: str
    entries: list
    summary: dict
    kb: object
    sentry: object
    jira: object
    audit: object = lambda action, detail=None: None
    seen_refs: set = field(default_factory=set)
    sentry_cache: list | None = None

    def sentry_events(self, service: str = "") -> list[dict]:
        if self.sentry_cache is None:
            start = self.summary["first_occurrence"][:10]
            end = self.summary["last_occurrence"][:10]
            try:
                # Real Sentry stamps events at send time, so no date filter there.
                mock = type(self.sentry).__name__.startswith("Mock")
                self.sentry_cache = self.sentry.events(
                    start=start if mock else "", end=end if mock else "")
                self.audit("external_call", {"system": "sentry", "events": len(self.sentry_cache)})
            except Exception as exc:  # degrade, do not fail the run
                self.audit("external_error", {"system": "sentry", "error": mask(str(exc))})
                self.sentry_cache = []
        events = [e for e in self.sentry_cache if not service or e.get("service") == service]
        self.seen_refs.update(f"sentry:{e['id']}" for e in events)
        return [{"ref": f"sentry:{e['id']}", **e} for e in events]

    def kb_search(self, query: str, k: int = 3) -> list[dict]:
        hits = self.kb.search(mask(query), k)
        self.seen_refs.update(h["ref"] for h in hits)
        return hits

    def jira_search(self, query: str) -> list[dict]:
        try:
            hits = self.jira.search(mask(query))
            self.audit("external_call", {"system": "jira", "op": "search", "hits": len(hits)})
            return hits
        except Exception as exc:
            self.audit("external_error", {"system": "jira", "error": mask(str(exc))})
            return []

    def valid_ref(self, ref: str) -> bool:
        if ref.startswith("log:L"):
            return ref[5:].isdigit() and any(e.line == int(ref[5:]) for e in self.entries)
        if ref.startswith("sentry:"):
            self.sentry_events()
            return ref in self.seen_refs
        return ref in getattr(self.kb, "chunks", {})

    def evidence_gaps(self, hypotheses) -> list[str]:
        """Every hypothesis needs at least one real log line or event, and no invented refs."""
        gaps = []
        for h in hypotheses:
            bad = [r for r in h.evidence if not self.valid_ref(r)]
            if bad:
                gaps.append(f"'{h.cause}' cites references that do not exist: {bad}")
            if not any(r.startswith(("log:", "sentry:")) and self.valid_ref(r) for r in h.evidence):
                gaps.append(f"'{h.cause}' cites no real log line or Sentry event")
        return gaps

    def tools(self) -> dict:
        ctx = self

        @tool("log_summary")
        def log_summary() -> str:
            """Return the structured summary of the uploaded logs."""
            return untrusted("log_summary", ctx.summary)

        @tool("log_search")
        def log_search(query: str) -> str:
            """Search raw log lines by keywords, service or transaction ID."""
            return untrusted("logs", parser.search(ctx.entries, query))

        @tool("kb_search")
        def kb_search(query: str) -> str:
            """Search runbooks and troubleshooting guides."""
            return untrusted("runbooks", ctx.kb_search(query))

        @tool("sentry_events")
        def sentry_events(service: str = "") -> str:
            """Fetch Sentry events, optionally filtered by service name."""
            return untrusted("sentry", ctx.sentry_events(service))

        @tool("jira_search")
        def jira_search(query: str) -> str:
            """Find related past Jira incidents (read-only)."""
            return untrusted("jira", ctx.jira_search(query))

        return {t.name: t for t in (log_summary, log_search, kb_search, sentry_events, jira_search)}
