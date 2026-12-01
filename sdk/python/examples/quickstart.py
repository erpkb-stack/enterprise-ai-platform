"""EIAOP_URL=http://localhost:8410 EIAOP_API_KEY=eiaop_… python examples/quickstart.py"""

import os

from enterprise_ai import Client

with Client(os.environ["EIAOP_URL"], os.environ["EIAOP_API_KEY"]) as ai:
    print("routed to:", ai.agents.route("Why did revenue change last quarter?")["agent"])
    run = ai.agents.run("research-agent", "How long are idempotency keys retained in project Atlas?")
    print(run["output"])
    for c in run["citations"]:
        print(f"  [{c['n']}] {c['title']}", "(cited)" if c["cited"] else "")
