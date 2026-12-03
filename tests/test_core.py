import pytest
from pydantic import ValidationError

from bankops.config import Settings
from bankops.masking import contains_secret, mask
from bankops.parser import parse_logs, search, severity_rule, summarize
from bankops.rag import KnowledgeBase
from bankops.schemas import InvestigationPlan, RootCauseAnalysis

SENSITIVE = [
    "01230045678901", "42101-1234567-1", "4111 1111 1111 1111", "4111111111111111",
    "PK36SCBL0000001123456702", "ali.khan@example.com", "03001234567",
]


@pytest.mark.parametrize("value", SENSITIVE)
def test_masks_identifiers(value):
    assert value not in mask(f"customer {value} failed")


@pytest.mark.parametrize("text", [
    "Password=Sup3rSecret;", "api_key: abc123def456", '"password": "hunter2xyz"',
    "Authorization: Bearer abcdef1234567890", "client_secret=zzz999"])
def test_masks_secrets(text):
    secret = text.split("=")[-1].split(": ")[-1].split()[-1].strip(';"')
    assert secret not in mask(text)
    assert not contains_secret(mask(text))


def test_keeps_evidence_fields():
    text = "2026-11-01 10:00:00 ERROR TXN-A10001 SqlException 1205 after 30000 ms"
    assert mask(text) == text


def test_parser_and_severity(scenario):
    summary = summarize(parse_logs(scenario["log"]))
    assert summary["error_count"] == 3
    assert summary["errors_by_service"] == {"TransferService": 3}
    assert "TXN-A10001" in summary["transaction_ids"]
    assert summary["first_occurrence"] < summary["last_occurrence"]
    assert severity_rule(summary) == "High"


@pytest.mark.parametrize("name,text", [
    ("a.json", '[{"timestamp":"2026-11-01T10:00:00","level":"error","service":"Pay","msg":"x"}]'),
    ("a.csv", "timestamp,level,service,msg\n2026-11-01 10:00:00,ERROR,Pay,x\n")])
def test_structured_formats(name, text):
    (entry,) = parse_logs(text, name)
    assert (entry.level, entry.service) == ("ERROR", "Pay")


def test_log_search(scenario):
    hits = search(parse_logs(scenario["log"]), "deadlock")
    assert hits and all("deadlock" in h["raw"].lower() for h in hits)


def test_retrieval(settings):
    hits = KnowledgeBase(f"{settings.data_dir}/runbooks").search("SMS OTP gateway 503", 3)
    assert len(hits) == 3
    assert "sms_outage.md" in hits[0]["ref"]


def test_schemas_reject_incomplete_output():
    with pytest.raises(ValidationError):
        InvestigationPlan(summary="x", steps=[])
    with pytest.raises(ValidationError):
        RootCauseAnalysis(hypotheses=[])


def test_config_reads_environment(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    assert Settings().llm_provider == "groq"
