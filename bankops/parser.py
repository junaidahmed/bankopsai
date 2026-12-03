"""Deterministic log parsing. Runs before any LLM call."""
import csv
import io
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass

TS = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?")
LEVEL = re.compile(r"\b(FATAL|CRITICAL|ERROR|ERR|WARNING|WARN|INFO|DEBUG)\b", re.I)
SERVICE = re.compile(r"\[([A-Za-z][\w.-]+)\]|\bservice=([\w.-]+)")
TXN = re.compile(r"\bTXN[-_]?[A-Z0-9]{4,}\b", re.I)
NORMAL = {"CRITICAL": "FATAL", "ERR": "ERROR", "WARNING": "WARN"}
ERROR_LEVELS = {"ERROR", "FATAL"}


@dataclass
class LogEntry:
    line: int
    raw: str
    timestamp: str = ""
    level: str = "INFO"
    service: str = "unknown"
    txn: str = ""


def _entry(number: int, raw: str, fields: dict | None = None) -> LogEntry:
    fields = {str(k).lower(): str(v) for k, v in (fields or {}).items() if v is not None}
    ts = TS.search(fields.get("timestamp", raw))
    level = LEVEL.search(fields.get("level", raw))
    service = SERVICE.search(raw)
    txn = TXN.search(raw)
    name = level.group(1).upper() if level else "INFO"
    return LogEntry(
        line=number,
        raw=raw,
        timestamp=ts.group(0) if ts else "",
        level=NORMAL.get(name, name),
        service=fields.get("service")
        or (next(g for g in service.groups() if g) if service else "unknown"),
        txn=txn.group(0) if txn else "",
    )


def _joined(record) -> str:
    if isinstance(record, dict):
        return " ".join(f"{k}={v}" for k, v in record.items())
    return str(record)


def parse_logs(text: str, filename: str = "app.log") -> list[LogEntry]:
    suffix = filename.lower().rsplit(".", 1)[-1]
    if suffix == "json":
        try:
            data = json.loads(text)
            records = data if isinstance(data, list) else [data]
            return [_entry(i, _joined(r), r if isinstance(r, dict) else None)
                    for i, r in enumerate(records, 1)]
        except json.JSONDecodeError:
            pass  # JSON lines or free text: fall through
    if suffix == "csv":
        rows = csv.DictReader(io.StringIO(text))
        return [_entry(i, _joined(r), r) for i, r in enumerate(rows, 1)]
    entries = []
    for number, raw in enumerate(text.splitlines(), 1):
        if raw.strip():
            entries.append(_entry(number, raw.strip()))
    return entries


def signature(raw: str) -> str:
    """Collapse variable parts so repeated errors group together."""
    out = TS.sub("", raw)
    out = TXN.sub("<txn>", out)
    out = re.sub(r"\b\d+(?:\.\d+)?\b", "<n>", out)
    return re.sub(r"\s+", " ", out).strip()[:200]


def summarize(entries: list[LogEntry], top: int = 8) -> dict:
    errors = [e for e in entries if e.level in ERROR_LEVELS]
    warnings = [e for e in entries if e.level == "WARN"]
    stamps = sorted(e.timestamp.replace(" ", "T") for e in errors + warnings if e.timestamp)
    groups = Counter(signature(e.raw) for e in errors + warnings)
    first_line = {}
    for e in errors + warnings:
        first_line.setdefault(signature(e.raw), e)
    return {
        "total_lines": len(entries),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "fatal_count": sum(e.level == "FATAL" for e in errors),
        "errors_by_service": dict(Counter(e.service for e in errors)),
        "first_occurrence": stamps[0] if stamps else "",
        "last_occurrence": stamps[-1] if stamps else "",
        "top_signatures": [
            {"ref": f"log:L{first_line[s].line}", "count": c, "example": first_line[s].raw[:300]}
            for s, c in groups.most_common(top)
        ],
        "transaction_ids": sorted({e.txn for e in errors + warnings if e.txn})[:20],
    }


def severity_rule(summary: dict) -> str:
    """Rule-based severity, given to agents as a hint."""
    if summary["fatal_count"]:
        return "Critical"
    if summary["error_count"] >= 3:
        return "High"
    if summary["error_count"]:
        return "Medium"
    return "Low"


def search(entries: list[LogEntry], query: str, limit: int = 15) -> list[dict]:
    terms = [t.lower() for t in query.split() if t]
    scored = []
    for e in entries:
        score = sum(t in e.raw.lower() for t in terms)
        if score:
            scored.append((score, e))
    scored.sort(key=lambda p: (-p[0], p[1].line))
    return [{"ref": f"log:L{e.line}", **asdict(e)} for _, e in scored[:limit]]
