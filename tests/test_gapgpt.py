"""GapGPT backend of call_json, with a fake OpenAI client (no network)."""
from types import SimpleNamespace

import httpx
import openai
import pytest

from qeymat import ai


def _resp(content, finish="stop"):
    msg = SimpleNamespace(content=content, refusal=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish)])


class FakeClient:
    def __init__(self, *results):
        self.results, self.calls = list(results), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def gap(monkeypatch):
    monkeypatch.delenv("GAPGPT_MODEL", raising=False)
    monkeypatch.setenv("GAPGPT_API_KEY", "test")

    def use(*results):
        client = FakeClient(*results)
        monkeypatch.setattr(ai, "_gapgpt_client", lambda: client)
        return client
    return use


def test_structured_output(gap):
    c = gap(_resp('{"a": 1}'))
    assert ai.call_json("sys", "hi", {"type": "object"}) == {"a": 1}
    assert c.calls[0]["response_format"]["type"] == "json_schema"
    assert c.calls[0]["model"] == "deepseek-v4.1-flash"


def test_falls_back_to_prompted_json(gap):
    bad = openai.BadRequestError("no json_schema", response=httpx.Response(400, request=httpx.Request("POST", "http://x")), body=None)
    c = gap(bad, _resp('```json\n{"a": 2}\n```'))
    assert ai.call_json("sys", "hi", {"type": "object"}) == {"a": 2}
    assert "response_format" not in c.calls[1] and "JSON Schema" in c.calls[1]["messages"][0]["content"]


def test_cut_off_is_unavailable(gap):
    gap(_resp('{"a"', finish="length"))
    with pytest.raises(ai.AIUnavailable):
        ai.call_json("sys", "hi", {"type": "object"})


def test_model_override(gap, monkeypatch):
    monkeypatch.setenv("GAPGPT_MODEL", "gpt-5.4-mini")
    c = gap(_resp('{}'))
    ai.call_json("sys", "hi", {"type": "object"})
    assert c.calls[0]["model"] == "gpt-5.4-mini"
