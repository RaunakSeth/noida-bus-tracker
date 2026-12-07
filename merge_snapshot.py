#!/usr/bin/env python3
import json, os
from datetime import datetime, timezone
from pathlib import Path

def dt(s): return datetime.fromisoformat(s.replace("Z","+00:00"))
p=Path("snapshot.json")
snapshot=json.loads(p.read_text())
batch=json.loads(Path("bus_snapshot.json").read_text())
by_id={r["id"]:r for r in snapshot["rows"]}
changed=0
for obs in batch["rows"]:
    row=by_id.get(obs["id"])
    if row is None: raise ValueError("Unrecognized service ID")
    if dt(obs["checkedAt"]) <= dt(row["checkedAt"]): continue
    if obs["count"] == 0 and obs["price"] is not None: raise ValueError("Invalid zero-count fare")
    if obs["count"] > 0 and (not isinstance(obs["price"],int) or not obs["seats"]): raise ValueError("Invalid observation")
    row.update(obs)
    changed+=1
if changed:
    snapshot["updatedAt"]=datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
    snapshot["note"]=f"{changed} verified Paytm seat maps saved; {len(batch['errors'])} errors. Unverified observations retained."
    p.write_text(json.dumps(snapshot,ensure_ascii=False,indent=2)+"\n")
print(f"Persisting {changed} observations; {len(batch['errors'])} failures")
