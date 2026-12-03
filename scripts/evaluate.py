"""Score the pipeline on the 12 scenarios.  python -m scripts.evaluate [--process both]"""
import argparse
import json
import statistics
import time
from dataclasses import replace
from pathlib import Path

from bankops.config import Settings
from bankops.integrations import MockJiraClient, MockSentryClient
from bankops.orchestrator import investigate


def matches(text: str, truth: dict) -> bool:
    return any(k in text.lower() for k in truth["keywords"])


def evaluate(s: Settings, pause: float = 0, limit: int | None = None) -> tuple[dict, list]:
    folders = sorted(p for p in Path(s.data_dir, "scenarios").iterdir() if p.is_dir())[:limit]
    rows = []
    for folder in folders:
        truth = json.loads((folder / "truth.json").read_text())
        row = {"scenario": folder.name, "completed": False}
        try:
            result = investigate(
                (folder / "description.txt").read_text(), (folder / "app.log").read_text(),
                "app.log", settings=s, jira=MockJiraClient(),
                sentry=MockSentryClient(json.loads((folder / "sentry.json").read_text())))
            hypotheses = result["report"]["hypotheses"]
            row.update(
                completed=True,
                top1=matches(hypotheses[0]["cause"], truth),
                top3=any(matches(h["cause"], truth) for h in hypotheses[:3]),
                severity=result["report"]["severity"] == truth["severity"],
                hit3=any(truth["runbook"] in r for r in result["retrieved"]),
                cited=sum(any(r.startswith(("log:", "sentry:")) for r in h["evidence"])
                          for h in hypotheses),
                hypotheses=len(hypotheses),
                seconds=result["metrics"]["seconds"], tokens=result["metrics"]["tokens"])
        except Exception as exc:
            row["error"] = str(exc)[:200]
        rows.append(row)
        print(json.dumps(row))
        time.sleep(pause)
    done = [r for r in rows if r["completed"]]

    def share(key):  # failed runs count as misses
        return f"{100 * sum(r.get(key, False) for r in rows) / len(rows):.0f}%"

    total = sum(r["hypotheses"] for r in done)
    return {
        "Top-1 root-cause accuracy (≥70%)": share("top1"),
        "Top-3 root-cause accuracy (≥90%)": share("top3"),
        "Severity accuracy (≥80%)": share("severity"),
        "Retrieval hit rate@3 (≥85%)": share("hit3"),
        "Evidence citation rate (100%)":
            f"{100 * sum(r['cited'] for r in done) / total:.0f}%" if total else "n/a",
        "Run completion rate (≥95%)": share("completed"),
        "Median time to report (s)":
            f"{statistics.median(r['seconds'] for r in done):.2f}" if done else "n/a",
        "Median tokens per run":
            f"{statistics.median(r['tokens'] for r in done):.0f}" if done else "n/a",
    }, rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--process", choices=["sequential", "hierarchical", "both"],
                    default="sequential")
    ap.add_argument("--pause", type=float, default=0, help="seconds between runs (free tier)")
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    s = Settings()
    modes = ["sequential", "hierarchical"] if args.process == "both" else [args.process]
    if s.llm_provider == "stub" and "hierarchical" in modes:
        raise SystemExit("The hierarchical comparison needs a real LLM (set LLM_PROVIDER).")
    tables = {m: evaluate(replace(s, process=m), args.pause, args.limit)[0] for m in modes}
    lines = [f"# Evaluation results (LLM: {s.llm_provider}, {s.llm_model or 'default model'})", ""]
    if s.llm_provider == "stub":
        lines += ["**Offline stub: a rule and retrieval baseline that checks the pipeline. "
                  "It is not a measure of LLM accuracy.**", ""]
    lines += ["| Metric | " + " | ".join(modes) + " |", "|---" * (len(modes) + 1) + "|"]
    for metric in tables[modes[0]]:
        lines.append(f"| {metric} | " + " | ".join(tables[m][metric] for m in modes) + " |")
    out = Path("docs", f"evaluation_{s.llm_provider}.md")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
