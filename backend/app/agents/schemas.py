from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())


class ModelSettings(Strict):
    model: str = "auto"
    fallbacks: list[str] = []
    temperature: float = Field(0.1, ge=0, le=2)
    max_tokens: int = Field(320, ge=16, le=16000)
    timeout_s: float = Field(300, ge=5, le=1800)
    priority: Literal["balanced", "quality", "latency", "cost"] = "balanced"
    min_quality: int = Field(1, ge=1, le=5)
    max_cost_usd: float | None = Field(None, ge=0)


class MemoryConfig(Strict):
    enabled: bool = True
    recall_types: list[str] = ["semantic", "long_term", "episodic", "shared"]
    recall_limit: int = Field(3, ge=0, le=20)
    history_turns: int = Field(4, ge=0, le=50)
    store_episodes: bool = False


class ContextConfig(Strict):
    retrieval: Literal["auto", "always", "never"] = "auto"
    knowledge_bases: list[str] = []  # names or ids; empty means every readable base
    overrides: dict[str, Any] = {}
    max_context_tokens: int = Field(3000, ge=256, le=200000)
    require_citations: bool = True


class SecurityPolicy(Strict):
    block_on_injection: bool = False
    redact_pii_output: bool = True
    redact_pii_input: bool = False
    require_approval_tools: list[str] = []


class EvaluationProfile(Strict):
    dataset: str | None = None
    thresholds: dict[str, float] = {}
    gate_publish: bool = False


class ExecutionConfig(Strict):
    max_tool_rounds: int = Field(2, ge=0, le=12)
    max_tool_calls: int = Field(6, ge=0, le=50)
    timeout_s: float = Field(900, ge=10, le=7200)
    tool_routing: Literal["auto", "all"] = "auto"
    max_concurrent: int = Field(20, ge=1, le=500)


class AgentConfig(Strict):
    instructions: str = Field(min_length=1, max_length=20000)
    model_settings: ModelSettings = ModelSettings()
    tools: list[str] = []
    mcp_servers: list[str] = []
    memory_config: MemoryConfig = MemoryConfig()
    context_config: ContextConfig = ContextConfig()
    security_policy: SecurityPolicy = SecurityPolicy()
    evaluation_profile: EvaluationProfile = EvaluationProfile()
    execution_config: ExecutionConfig = ExecutionConfig()


class AgentCreate(Strict):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field("", max_length=1000)
    domain: str = Field("general", max_length=40)
    team_id: str | None = None
    config: AgentConfig


class AgentUpdate(Strict):
    name: str | None = Field(None, min_length=2, max_length=80)
    description: str | None = Field(None, max_length=1000)
    domain: str | None = Field(None, max_length=40)
    team_id: str | None = None
    config: AgentConfig | None = None
    changelog: str = Field("", max_length=500)


class ExecuteRequest(Strict):
    input: str = Field(min_length=1, max_length=20000)
    conversation_id: str | None = None
    environment: Literal["development", "staging", "production"] | None = None
    version: int | None = None
    model: str | None = None
    wait: bool = False
