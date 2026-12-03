from bankops import orchestrator
from bankops.llm import StubLLM
from tests.test_agents import run


def test_busy_model_is_retried(settings, scenario, monkeypatch):
    monkeypatch.setattr(orchestrator.time, "sleep", lambda s: None)
    original, failed = StubLLM._answer, []

    def busy_once(self, name):
        if name == "plan" and not failed:
            failed.append(1)
            raise RuntimeError("503 UNAVAILABLE")
        return original(self, name)

    monkeypatch.setattr(StubLLM, "_answer", busy_once)
    assert run(settings, scenario)["report"] and failed
