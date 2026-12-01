"""The SDK against a real HTTP server running this application."""

import asyncio
import hashlib
import hmac
import sys
import time
from pathlib import Path

import pytest
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "sdk" / "python"))
from enterprise_ai import Client, PlatformError, verify_signature  # noqa: E402

from tests.conftest import drain, make_tenant  # noqa: E402


async def test_sdk_end_to_end(client, tmp_path) -> None:
    from app.main import app

    t = await make_tenant(client)
    key = (await t.data("POST", "/auth/api-keys", json={"name": "sdk"}))["key"]
    server = uvicorn.Server(uvicorn.Config(app, port=8498, log_level="error", lifespan="off"))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110
        await asyncio.sleep(0.05)

    async def call(fn, *a, **k):
        fut = asyncio.create_task(asyncio.to_thread(fn, *a, **k))
        while not fut.done():
            await drain()
            await asyncio.sleep(0.05)
        return fut.result()

    ai = Client("http://127.0.0.1:8498", key)
    a = await call(ai.agents.create, "SDK agent", "Answer briefly.", model="test-engine", tools=["calculate"],
                   context_config={"retrieval": "never"}, memory_config={"enabled": False})
    run = await call(ai.agents.run, a["slug"], 'calculate "6*7"')
    assert run["status"] == "completed" and "42" in run["output"]
    events = await call(lambda: list(ai.agents.stream(a["slug"], "say hi")))
    assert events[0]["type"] == "accepted" and events[-1]["type"] == "completed"
    kb = await call(ai.knowledge.create_base, "SDK base")
    f = tmp_path / "n.txt"
    f.write_text("The launch code name is Osprey.")
    await call(ai.knowledge.upload, kb["id"], f)
    await drain()
    hits = await call(ai.knowledge.search, "launch code name")
    assert hits["hits"][0]["title"] == "n.txt"
    wf = await call(ai.workflows.create, "SDK flow", [{"key": "i", "type": "input"}, {"key": "o", "type": "output"}], [{"source": "i", "target": "o"}])
    assert (await call(ai.workflows.run, wf["id"], "hello"))["output"]["output"] == "hello"
    with pytest.raises(PlatformError) as e:
        await call(ai.agents.get, "missing")
    assert e.value.code == "not_found" and e.value.request_id
    ai.close()
    server.should_exit = True
    await task


def test_webhook_verification() -> None:
    ts = str(int(time.time()))
    sig = "v1=" + hmac.new(b"s", f"{ts}.{{}}".encode(), hashlib.sha256).hexdigest()
    assert verify_signature("s", ts, b"{}", sig)
    assert not verify_signature("s", ts, b"{ }", sig) and not verify_signature("x", ts, b"{}", sig)
    assert not verify_signature("s", str(int(ts) - 4000), b"{}", sig)


