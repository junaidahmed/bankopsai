"""Typed outputs. Every agent returns one of these."""
from enum import Enum

from pydantic import BaseModel, Field


class Severity(str, Enum):
    critical = "Critical"
    high = "High"
    medium = "Medium"
    low = "Low"


class Confidence(str, Enum):
    high = "High"
    medium = "Medium"
    low = "Low"


class InvestigationPlan(BaseModel):
    summary: str = Field(min_length=1)
    steps: list[str] = Field(min_length=1)
    focus_services: list[str] = []


class ValidationResult(BaseModel):
    approved: bool
    gaps: list[str] = []


class LogFindings(BaseModel):
    severity: Severity
    errors: list[str] = Field(min_length=1)
    warnings: list[str] = []
    transaction_ids: list[str] = []
    anomalies: list[str] = []


class KnowledgeItem(BaseModel):
    ref: str = Field(description="runbook:<file>#<section>")
    relevance: str


class KnowledgeContext(BaseModel):
    items: list[KnowledgeItem] = []
    notes: str = ""


class Hypothesis(BaseModel):
    cause: str = Field(min_length=3)
    confidence: Confidence
    evidence: list[str] = Field(
        default=[], description="log:L<n>, sentry:<event id> or runbook:<file>#<section>"
    )
    reasoning: str = ""


class RootCauseAnalysis(BaseModel):
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=5)
    information_gaps: list[str] = []


class IncidentReport(BaseModel):
    title: str
    severity: Severity
    summary: str
    findings: list[str] = []
    hypotheses: list[Hypothesis] = []
    recommendations: list[str] = Field(min_length=1)
    information_gaps: list[str] = []


class JiraDraft(BaseModel):
    summary: str = Field(min_length=1, max_length=250)
    severity: Severity
    description: str
    existing_issue_key: str | None = None


class ReportBundle(BaseModel):
    report: IncidentReport
    jira: JiraDraft
