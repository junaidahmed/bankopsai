"""LLM selection. `stub` is an offline stand-in for tests and demos without an API key."""
import json

from crewai import LLM
from crewai.llms.base_llm import BaseLLM

from .config import Settings
from .rag import tokens

DEFAULTS = {
    "gemini": "gemini/gemini-3.8-flash",
    "groq": "groq/openai/gpt-oss-120b",
    "openai": "openai/gpt-4o-mini",
    "ollama": "ollama/qwen3.5:4b",
}


class StubLLM(BaseLLM):
    """Returns schema-valid answers built by simple rules from the run evidence.

    It does not reason. It names the best-matching runbook as the cause, so its evaluation
    scores are a retrieval baseline and say nothing about LLM quality.
    """

    run_context: object = None

    def supports_function_calling(self) -> bool:
        return False

    def call(self, messages, tools=None, callbacks=None, available_functions=None,
             from_task=None, from_agent=None, response_model=None):
        name = getattr(from_task, "name", None) or ""
        payload = json.dumps(self._answer(name))
        if response_model is not None:
            return payload
        return f"Thought: I now know the final answer\nFinal Answer: {payload}"

    def _answer(self, name: str) -> dict:
        ctx = self.run_context
        summary = ctx.summary
        signatures = summary["top_signatures"]
        query = ctx.description + " " + " ".join(s["example"] for s in signatures)
        hits = ctx.kb_search(query, 3)
        refs = [s["ref"] for s in signatures[:3]] or [f"log:L{ctx.entries[0].line}"]
        events = [e["ref"] for e in ctx.sentry_events()][:2]
        titles = [h["text"].split("\n")[0] for h in hits]
        severity = _severity(summary)
        hypotheses = [
            {"cause": t, "confidence": c, "evidence": refs[:2] + events[:1] + [h["ref"]],
             "reasoning": f"Runbook match on terms: {', '.join(sorted(set(tokens(t)))[:5])}"}
            for t, c, h in zip(titles, ["Medium", "Low", "Low"], hits, strict=False)
        ]
        errors = [s["example"] for s in signatures[:4]] or ["No errors or warnings found"]
        gaps = ["Offline stub mode: no LLM reasoning was applied"]
        recommendations = [f"Review the steps in {h['ref']}" for h in hits[:2]]
        if name == "plan":
            return {"summary": "Analyse logs, retrieve runbooks, correlate events, report.",
                    "steps": ["Analyse logs", "Retrieve runbooks", "Investigate", "Report"],
                    "focus_services": list(summary["errors_by_service"])}
        if name == "logs":
            return {"severity": severity, "errors": errors,
                    "transaction_ids": summary["transaction_ids"]}
        if name == "knowledge":
            return {"items": [{"ref": h["ref"], "relevance": "Lexical match"} for h in hits]}
        if name == "investigate":
            return {"hypotheses": hypotheses, "information_gaps": gaps}
        if name == "validate":
            return {"approved": True, "gaps": []}
        title = f"Incident: {titles[0]}"
        return {
            "report": {"title": title, "severity": severity, "summary": ctx.description,
                       "findings": errors, "hypotheses": hypotheses,
                       "recommendations": recommendations, "information_gaps": gaps},
            "jira": {"summary": title[:250], "severity": severity,
                     "description": f"{ctx.description}\nProbable cause: {titles[0]}\n"
                                    f"Evidence: {', '.join(hypotheses[0]['evidence'])}\n"
                                    f"Actions: {'; '.join(recommendations)}"},
        }


def _severity(summary: dict) -> str:
    from .parser import severity_rule

    return severity_rule(summary)

def make_llm(s: Settings, ctx):
    if s.llm_provider == "stub":
        return StubLLM(model="stub", run_context=ctx)
    if s.llm_provider not in DEFAULTS:
        raise ValueError(f"Unknown LLM_PROVIDER '{s.llm_provider}'")
    extra = {}
    if s.llm_provider == "ollama":        
        extra = {"reasoning_effort": "none", "context_window_size": 8192, "max_tokens": 2000}
    return LLM(model=s.llm_model or DEFAULTS[s.llm_provider], temperature=0.1, **extra)

def make_chat_llm(s: Settings):
    """A plain chat model for the help assistant. None means use the offline rules."""
    if s.llm_provider == "stub":
        return None
    if s.llm_provider not in DEFAULTS:
        raise ValueError(f"Unknown LLM_PROVIDER '{s.llm_provider}'")
    return LLM(model=s.llm_model or DEFAULTS[s.llm_provider], temperature=0.2, max_tokens=1500)