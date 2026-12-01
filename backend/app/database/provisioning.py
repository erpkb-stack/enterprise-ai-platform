"""What every new organization starts with: providers, models and built-in tools. No demo content."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.plugins import registry
from app.database.models import Model, ModelProvider, Tool

PROVIDERS = [  # name, kind, base_url, env key
    ("Ollama", "ollama", "", None),
    ("Anthropic Claude", "anthropic", "https://api.anthropic.com", "ANTHROPIC_API_KEY"),
    ("Google Gemini", "gemini", "https://generativelanguage.googleapis.com", "GEMINI_API_KEY"),
    ("OpenAI-compatible", "openai_compatible", "", "OPENAI_API_KEY"),
    ("Hugging Face", "huggingface", "https://router.huggingface.co/v1", "HUGGINGFACE_API_KEY"),
    ("Transformers (in process)", "transformers", "", None),
    ("Test engine (rule-based, not an LLM)", "test_engine", "", None),
]
# Hosted models carry no price until an administrator enters contract rates: an unknown cost is shown as unknown.
MODELS = [  # provider kind, name, display, capabilities, context, max out, tier, cost in, cost out, options, enabled
    ("ollama", "llama3.2:3b", "Llama 3.2 3B (local)", ["chat", "tools", "json"], 8192, 1024, 2, 0.0, 0.0, {"num_ctx": 4096}, True),
    ("ollama", "llama3.1:8b", "Llama 3.1 8B (local)", ["chat", "tools", "json"], 16384, 2048, 3, 0.0, 0.0, {"num_ctx": 4096}, False),
    ("ollama", "nomic-embed-text", "Nomic Embed Text (local)", ["embed"], 2048, 1, 2, 0.0, 0.0, {}, True),
    ("anthropic", "claude-opus-5-5", "Claude Opus 5.5", ["chat", "tools", "json", "vision"], 200000, 16000, 5, None, None, {}, True),
    ("anthropic", "claude-sonnet-5-5", "Claude Sonnet 5.5", ["chat", "tools", "json", "vision"], 200000, 16000, 4, None, None, {}, True),
    ("anthropic", "claude-haiku-5-5", "Claude Haiku 5.5", ["chat", "tools", "json", "vision"], 200000, 16000, 3, None, None, {}, True),
    ("test_engine", "test-engine", "Test engine", ["chat", "tools", "json"], 32000, 4000, 1, 0.0, 0.0, {}, True),
    ("test_engine", "test-embed", "Test engine embeddings", ["embed"], 8000, 1, 1, 0.0, 0.0, {}, True),
]


async def provision_organization(db: AsyncSession, org_id: str) -> None:
    have = {p.name: p for p in (await db.scalars(select(ModelProvider).where(ModelProvider.organization_id == org_id))).all()}
    by_kind: dict[str, ModelProvider] = {}
    for name, kind, base, env in PROVIDERS:
        row = have.get(name)
        if row is None:
            if kind == "openai_compatible" and get_settings().openai_api_key:
                base = get_settings().openai_base_url
            row = ModelProvider(organization_id=org_id, name=name, kind=kind, base_url=base or (
                "https://api.openai.com/v1" if kind == "openai_compatible" else ""), env_key=env)
            db.add(row)
            await db.flush()
        by_kind[kind] = row
    known = set((await db.scalars(select(Model.name).where(Model.organization_id == org_id))).all())
    for kind, name, display, caps, ctx, out, tier, ci, co, opts, enabled in MODELS:
        if name not in known:
            db.add(Model(organization_id=org_id, provider_id=by_kind[kind].id, name=name, display_name=display, capabilities=caps,
                         context_window=ctx, max_output=out, quality_tier=tier, cost_input_per_m=ci, cost_output_per_m=co,
                         options=opts, enabled=enabled))
    tools = {t.name: t for t in (await db.scalars(select(Tool).where(Tool.organization_id == org_id, Tool.kind == "builtin"))).all()}
    for t in registry.tools.values():
        row = tools.get(t.name)
        if row is None:
            db.add(Tool(organization_id=org_id, name=t.name, description=t.description, kind="builtin", input_schema=t.input_schema,
                        keywords=t.keywords, risk=t.risk, requires_approval=t.requires_approval, permission_code=t.permission_code,
                        timeout_s=t.timeout_s))
        else:  # code owns the contract; operators own enabled/approval/timeout
            row.description, row.input_schema, row.keywords, row.permission_code = t.description, t.input_schema, t.keywords, t.permission_code
    await db.flush()
