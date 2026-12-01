"""Adapters against recorded wire formats: what we send, and how we read what comes back."""

import json

import httpx
import pytest

from app.core.errors import ProviderError, ProviderUnconfigured
from app.models import providers as p
from app.models.base import ChatMessage, ChatRequest, ToolCall, ToolSpec

TOOL = ToolSpec("lookup", "Look up", {"type": "object", "properties": {"q": {"type": "string"}}, "additionalProperties": False})
REQ = ChatRequest([ChatMessage("system", "S"), ChatMessage("user", "U"), ChatMessage("assistant", "", [ToolCall("c1", "lookup", {"q": "x"})]),
                   ChatMessage("tool", "R", tool_call_id="c1", name="lookup")], model="m", tools=[TOOL], max_tokens=50)


def wire(provider, lines: list[str], status: int = 200) -> dict:
    seen: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(url=str(req.url), headers=dict(req.headers), body=json.loads(req.content))
        return httpx.Response(status, text="\n\n".join(lines))

    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return seen


async def collect(provider, req=REQ):
    out = [d async for d in provider.stream(req)]
    return ("".join(d.text for d in out), [d.tool_call for d in out if d.tool_call],
            max((d.input_tokens or 0 for d in out), default=0), max((d.output_tokens or 0 for d in out), default=0))


async def test_openai() -> None:
    pr = p.OpenAICompatibleProvider("https://api.openai.com/v1", "k")
    seen = wire(pr, ['data: {"choices":[{"delta":{"content":"Hi"}}]}',
                     'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"a","function":{"name":"lookup","arguments":"{\\"q\\":"}}]}}]}',
                     'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"z\\"}"}}]},"finish_reason":"tool_calls"}]}',
                     'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":3}}', "data: [DONE]"])
    text, calls, ti, to = await collect(pr)
    assert (text, ti, to) == ("Hi", 7, 3) and calls[0].arguments == {"q": "z"}
    assert seen["headers"]["authorization"] == "Bearer k" and seen["body"]["messages"][3]["tool_call_id"] == "c1"


async def test_anthropic() -> None:
    pr = p.AnthropicProvider("https://api.anthropic.com", "k")
    ev = [{"type": "message_start", "message": {"usage": {"input_tokens": 9}}},
          {"type": "content_block_start", "content_block": {"type": "text", "text": ""}},
          {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hello"}}, {"type": "content_block_stop"},
          {"type": "content_block_start", "content_block": {"type": "tool_use", "id": "t1", "name": "lookup"}},
          {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '{"q":"z"}'}}, {"type": "content_block_stop"},
          {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 4}}]
    seen = wire(pr, [f"data: {json.dumps(e)}" for e in ev])
    text, calls, ti, to = await collect(pr)
    assert (text, ti, to) == ("Hello", 9, 4) and calls[0].name == "lookup"
    b = seen["body"]
    assert b["system"] == "S" and "temperature" not in b and b["messages"][2]["content"][0]["type"] == "tool_result"
    assert seen["headers"]["x-api-key"] == "k"


async def test_gemini_strips_unsupported_schema() -> None:
    pr = p.GeminiProvider("https://g.example", "k")
    seen = wire(pr, ['data: {"candidates":[{"content":{"parts":[{"text":"Yo"},{"functionCall":{"name":"lookup","args":{"q":"z"}}}]},"finishReason":"STOP"}],'
                     '"usageMetadata":{"promptTokenCount":5,"candidatesTokenCount":2}}'])
    text, calls, ti, to = await collect(pr)
    assert (text, ti, to) == ("Yo", 5, 2) and calls[0].arguments == {"q": "z"}
    assert "additionalProperties" not in json.dumps(seen["body"]["tools"]) and "k" not in seen["url"].split("?")[1]


async def test_ollama() -> None:
    pr = p.OllamaProvider("http://o")
    wire(pr, ['{"message":{"content":"A"}}', '{"message":{"tool_calls":[{"function":{"name":"lookup","arguments":{"q":"z"}}}]}}',
              '{"done":true,"prompt_eval_count":3,"eval_count":1}'])
    text, calls, ti, _ = await collect(pr)
    assert text == "A" and calls[0].arguments == {"q": "z"} and ti == 3


@pytest.mark.parametrize("status,retryable", [(429, True), (503, True), (400, False), (401, False)])
async def test_error_taxonomy(status: int, retryable: bool) -> None:
    pr = p.OpenAICompatibleProvider("https://api.openai.com/v1", "k")
    wire(pr, ["nope"], status)
    with pytest.raises(ProviderError) as e:
        await collect(pr)
    assert e.value.retryable is retryable


@pytest.mark.parametrize("cls", [p.AnthropicProvider, p.GeminiProvider])
async def test_missing_key_is_unconfigured(cls) -> None:
    with pytest.raises(ProviderUnconfigured):
        await collect(cls("https://x.example", ""))
