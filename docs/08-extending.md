# Extending the platform

Name modules in `EIAOP_PLUGINS=team_x.plugin`. Each exposes `register(registry)`:

```python
from app.tools.base import BuiltinTool, obj

async def stock_level(ctx, args):            # ctx.principal carries the caller's tenant and rights
    return {"sku": args["sku"], "on_hand": 12}

def register(registry):
    registry.register_tool(BuiltinTool("stock_level", "Get stock on hand for a SKU",
                                       obj(["sku"], sku={"type": "string"}), stock_level, permission_code="tools.execute"))
    # registry.register_provider / register_reranker / register_tool_adapter / register_metric
```
Tools are provisioned to organizations by `provision_organization` (new tenants automatically; existing ones on the next seed or migration job).
Interfaces: `sdk/python/enterprise_ai/interfaces.py`. Callers outside the process use the SDK or REST. Events: signed webhooks, SSE and WebSocket.
To replace the workflow engine, implement `WorkflowEngine` and call `set_engine`.
