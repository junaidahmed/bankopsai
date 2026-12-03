"""Runs the investigation: sequential with Supervisor validation, or CrewAI hierarchical."""
import json
import logging
import time

from crewai import Crew, Process, Task
from langsmith import traceable
from pydantic import BaseModel

from . import schemas as S
from .agents import build_agent
from .config import Settings
from .context import RunContext, untrusted
from .llm import make_llm
from .masking import mask, mask_obj
from .parser import parse_logs, severity_rule, summarize
from .rag import KnowledgeBase

log = logging.getLogger("bankops")


def log_event(**fields):
    log.info(json.dumps(fields, default=str))


def _dump(model: BaseModel) -> str:
    return untrusted("agent_output", model.model_dump(mode="json"))


class Investigation:
    def __init__(self, ctx: RunContext, settings: Settings, on_progress):
        self.ctx, self.s, self.progress = ctx, settings, on_progress
        llm = self.llm = make_llm(settings, ctx)
        self.tokens_used = 0
        tools = ctx.tools()
        self.agents = {
            k: build_agent(k, llm, tools)
            for k in ("supervisor", "log_analyst", "librarian", "investigator", "reporter")
        }
        self.metrics: list[dict] = []
        self.rpm = None if settings.llm_provider in ("stub", "ollama") else 8

    # No-op unless LANGSMITH_TRACING=true. `self` (which holds settings) is never traced.
    @traceable(name="agent_step", process_inputs=lambda i: {k: str(v) for k, v in i.items()
                                                          if k in ("name", "agent", "prompt")})
    def step(self, name: str, agent: str, prompt: str, schema: type[BaseModel], guardrail=None):
        """One CrewAI task. A failed guardrail sends the work back once."""
        self.progress("agent_started", {"agent": agent, "step": name})
        started = time.perf_counter()
        task = Task(
            name=name, description=prompt, agent=self.agents[agent], output_pydantic=schema,
            expected_output=f"Only a JSON object matching {schema.__name__}.",
            guardrail=guardrail, guardrail_max_retries=1,
        )
        crew = Crew(agents=[self.agents[agent]], tasks=[task], max_rpm=self.rpm, verbose=False)
        output = self.kickoff(crew)
        if output.pydantic is None:
            raise ValueError(f"{agent} returned output that does not match {schema.__name__}")
        metric = {"agent": agent, "step": name,
                  "seconds": round(time.perf_counter() - started, 2),
                  "tokens": self.new_tokens()}
        self.metrics.append(metric)
        log_event(event="agent_finished", **metric)
        self.progress("agent_finished", metric)
        return output.pydantic

    def new_tokens(self) -> int:
        total = self.llm.get_token_usage_summary().total_tokens
        added, self.tokens_used = total - self.tokens_used, total
        return added

    def kickoff(self, crew, waits=(10, 30, 60)):
        """Wait and retry when the model is busy or rate limited."""
        for wait in (*waits, None):
            try:
                return crew.kickoff()
            except Exception as exc:
                busy = any(c in str(exc) for c in ("503", "429", "UNAVAILABLE"))
                if wait is None or not busy:
                    raise
                print(f"Model busy, retrying in {wait}s ...", flush=True)
                time.sleep(wait)

    def evidence_guardrail(self, output):
        result = output.pydantic
        if result is None:  # CrewAI can call guardrails before parsing the raw text
            raw = output.raw
            try:
                result = S.RootCauseAnalysis.model_validate_json(
                    raw[raw.find("{"): raw.rfind("}") + 1])
            except ValueError:
                return False, "Return only a JSON object matching RootCauseAnalysis."
        gaps = self.ctx.evidence_gaps(result.hypotheses)
        if gaps:
            self.progress("sent_back", {"step": "investigate", "gaps": gaps})
            return False, "Fix these evidence gaps: " + "; ".join(gaps)
        return True, output.raw

    def header(self) -> str:
        return (untrusted("incident_description", self.ctx.description) + "\n"
                + untrusted("log_summary", self.ctx.summary)
                + f"\nRule-based severity hint: {severity_rule(self.ctx.summary)}\n"
                + "Severity levels: Critical = core service down or money/data wrong; "
                "High = core customer function failing or a service crashing; "
                "Medium = supporting function degraded or a workaround exists; "
                "Low = no customer impact. Judge by business impact over the hint.\n")

    def run_sequential(self):
        head = self.header()
        plan = self.step("plan", "supervisor",
                         head + "Write a short investigation plan.", S.InvestigationPlan)
        findings = self.step(
            "logs", "log_analyst",
            head + f"Plan: {_dump(plan)}\nAnalyse the logs with your tools. Classify severity "
            "as Critical (outage or data integrity risk), High, Medium or Low.", S.LogFindings)
        knowledge = self.step(
            "knowledge", "librarian",
            head + f"Findings: {_dump(findings)}\nUse kb_search and return the matching sections, "
            "copying each ref exactly.", S.KnowledgeContext)
        evidence = (
            head + f"Findings: {_dump(findings)}\nRunbooks: {_dump(knowledge)}\n"
            + untrusted("sentry", self.ctx.sentry_events()) + "\n"
            "Rank up to 3 root-cause hypotheses, most likely first. Name each cause "
            "specifically. Every hypothesis must cite at least one log:L<n> or sentry:<id> "
            "reference copied exactly from the data or your tools. List information gaps.")
        analysis = self.step("investigate", "investigator", evidence, S.RootCauseAnalysis,
                             self.evidence_guardrail)
        verdict = self.step(
            "validate", "supervisor",
            head + f"Analysis: {_dump(analysis)}\nCheck that each hypothesis is supported by its "
            "evidence. Set approved=false and list gaps if not.", S.ValidationResult)
        if not verdict.approved:
            self.progress("sent_back", {"step": "investigate", "gaps": verdict.gaps})
            analysis = self.step(
                "investigate", "investigator",
                evidence + untrusted("supervisor_feedback", verdict.gaps),
                S.RootCauseAnalysis, self.evidence_guardrail)
        query = " ".join(h.cause for h in analysis.hypotheses)
        bundle = self.step(
            "report", "reporter",
            head + f"Findings: {_dump(findings)}\nAnalysis: {_dump(analysis)}\n"
            "Write the incident report and a Jira draft. Recommendations are for humans to "
            "carry out; do not claim any action was taken. "
            "Take recommendations from the matching runbook actions.\n"
            + untrusted("runbooks", self.ctx.kb_search(query)), S.ReportBundle)
        return plan, findings, knowledge, analysis, bundle

    def run_hierarchical(self):
        """A manager LLM delegates freely. Used for the comparison in the evaluation."""
        self.progress("agent_started", {"agent": "manager", "step": "hierarchical"})
        started = time.perf_counter()
        manager = self.agents["supervisor"]
        manager.allow_delegation = True
        workers = [a for k, a in self.agents.items() if k != "supervisor"]
        task = Task(
            name="report",
            description=self.header() + "Delegate log analysis, runbook retrieval and root-cause "
            "investigation to your coworkers, then produce the incident report and Jira draft. "
            "Every hypothesis must cite log:L<n> or sentry:<id> references.",
            expected_output="Only a JSON object matching ReportBundle.",
            output_pydantic=S.ReportBundle)
        crew = Crew(agents=workers, tasks=[task], manager_agent=manager,
                    process=Process.hierarchical, max_rpm=self.rpm, verbose=False)
        output = crew.kickoff()
        if output.pydantic is None:
            raise ValueError("Hierarchical run did not return a ReportBundle")
        self.metrics.append({"agent": "manager", "step": "hierarchical",
                             "seconds": round(time.perf_counter() - started, 2),
                             "tokens": self.new_tokens()})
        return None, None, None, None, output.pydantic


def investigate(description: str, log_text: str, filename: str, *, settings: Settings,
                sentry, jira, on_progress=None) -> dict:
    """Mask, parse, run the agents and return a JSON-serialisable result."""
    started = time.perf_counter()
    progress = on_progress or (lambda action, detail=None: None)
    description = mask(description)
    entries = parse_logs(mask(log_text), filename)
    if not entries:
        raise ValueError("No log lines found in the upload")
    summary = summarize(entries)
    progress("parsed", {"lines": len(entries), "errors": summary["error_count"]})
    kb = KnowledgeBase(f"{settings.data_dir}/runbooks")
    ctx = RunContext(description, entries, summary, kb, sentry, jira, audit=progress)
    run = Investigation(ctx, settings, progress)
    hierarchical = settings.process == "hierarchical"
    plan, findings, knowledge, analysis, bundle = (
        run.run_hierarchical() if hierarchical else run.run_sequential())

    report = bundle.report
    bundle.jira.existing_issue_key = None
    if analysis is not None:  # the validated analysis is authoritative, not the reporter's copy
        report.hypotheses = analysis.hypotheses
    gaps = ctx.evidence_gaps(report.hypotheses)
    if not report.hypotheses or gaps:
        raise ValueError("Report rejected, hypotheses lack evidence: " + "; ".join(gaps))

    def dump(model):
        return model.model_dump(mode="json") if model else None

    return mask_obj({
        "plan": dump(plan), "findings": dump(findings), "knowledge": dump(knowledge),
        "report": dump(report), "jira": dump(bundle.jira), "log_summary": summary,
        "retrieved": [h["ref"] for h in kb.search(
            description + " " + " ".join(s["example"] for s in summary["top_signatures"]), 3)],
        "metrics": {"seconds": round(time.perf_counter() - started, 2),
                    "tokens": sum(m["tokens"] for m in run.metrics), "steps": run.metrics},
        "mode": {"llm": settings.llm_provider, "process": settings.process},
    })
