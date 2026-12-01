"""Run the five scenarios against a running stack with a real model. Optional arguments pick scenarios, e.g. 1 4."""
import sys
import time
from pathlib import Path

import httpx

pw=[l.split("=",1)[1].strip() for l in open(Path(__file__).resolve().parents[1]/".env") if l.startswith("SEED_ADMIN_PASSWORD")][0]
B="http://localhost:8410/api/v1"
c=httpx.Client(timeout=60)
def login():
    c.headers["Authorization"]="Bearer "+c.post(B+"/auth/login",json={"email":"admin@halden.example.com","password":pw}).json()["data"]["access_token"]
def get(p):
    r=c.get(B+p)
    if r.status_code==401: login(); r=c.get(B+p)
    return r.json()["data"]
def post(p,j): 
    login(); r=c.post(B+p,json=j); assert r.status_code<300,(p,r.text); return r.json()["data"]
def wait(p,t=3600):
    t0=time.time()
    while time.time()-t0<t:
        d=get(p)
        if d["status"] in("completed","failed","cancelled","waiting_approval"): return d
        time.sleep(4)
    return d
def agent(slug,q):
    e=post(f"/agents/{slug}/execute",{"input":q}); d=wait(f"/executions/{e['id']}")
    print("\n==",slug,"|",d["status"],round(d["latency_ms"] or 0),"ms | tools",[t["tool_name"] for t in d["tool_executions"]],"|",d["routing"].get("reasons")); print(d["output"] or d["error"],flush=True); return d
login()
which=sys.argv[1:] or list("14235")
if "2" in which:
    d=agent("business-analyst","Compare revenue across the last four quarters and identify unusual changes.")
    for a in d["artifacts"]:
        if a["type"]=="sql_query":
            q=get("/analytics/queries/"+a["query_id"]); print(q["sql"]); print(q["rows"]); print([i["kind"]+": "+i["text"] for i in q["insights"]],flush=True)
if "3" in which:
    w=[x for x in get("/workflows") if x["name"]=="Performance investigation"][0]
    e=post(f"/workflows/{w['id']}/execute",{"input":{"question":"Investigate why our application performance degraded."}})
    d=wait(f"/workflow-executions/{e['id']}"); print("\n== workflow",d["status"],round(d["latency_ms"] or 0),d["error"]); print(d["output"].get("output"))
    for ev in d["output"].get("evidence") or []: print("-",ev["agent"],ev["status"],ev["tools"],"::",ev["finding"][:400])
    s=d["output"].get("synthesis") or {}; print({k:s.get(k) for k in("grounded_rate","citation_accuracy","missing")},flush=True)
if "5" in which:
    ds=[x for x in get("/evaluation/datasets") if x["kind"]=="generation"][0]
    p=post("/evaluation/compare-versions",{"dataset_id":ds["id"],"agent":"research-agent","baseline_version":1,"candidate_version":2})
    d=wait("/evaluation/runs/"+p["candidate_run_id"],7200); print("\n== eval",d["status"],d["error"])
    cm=d["comparison"]; print(cm.get("verdict"),cm.get("answer"))
    for m in cm.get("metrics",[]): print("  ",m["metric"],round(m["baseline"],3),"->",round(m["candidate"],3),m["verdict"],[round(m["ci_low"],2),round(m["ci_high"],2)],"n",m["n"])
    agent("quality-analyst","Did the latest prompt change reduce answer quality?")
if "1" in which: agent("research-agent","Find all documents related to the Atlas project and summarize the technical decisions.")
if "4" in which: agent("project-assistant","Retrieve the latest project status for Atlas from our internal project management system.")
