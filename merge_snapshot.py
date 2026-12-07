#!/usr/bin/env python3
"""Merge observations and maintain the future service catalog."""
import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
def dt(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))

def departure(row):
    return datetime.fromisoformat(row["day"] + "T" + row["departure"]).replace(tzinfo=IST)

def merge(snapshot, batch, now=None):
    now = now or datetime.now(timezone.utc)
    run_at = batch["finishedAt"]
    by_id = {r["id"]: r for r in snapshot["rows"]}
    archive = {r["id"]: r for r in snapshot.get("archived", [])}
    changed = 0
    for obs in batch["rows"]:
        row = by_id.get(obs["id"])
        if row is None:
            if obs["id"] in archive:
                continue
            raise ValueError("Unrecognized service ID")
        if row.get("checkedAt") and dt(obs["checkedAt"]) <= dt(row["checkedAt"]):
            continue
        if obs["count"] == 0 and obs["price"] is not None:
            raise ValueError("Invalid zero-count fare")
        if obs["count"] > 0 and (not isinstance(obs["price"], int) or not obs["seats"]):
            raise ValueError("Invalid observation")
        row.update(obs)
        row.update(status="available" if obs["count"] > 0 else "sold_out", lastAttemptAt=obs["checkedAt"])
        row.pop("lastError", None)
        changed += 1
    for error in batch["errors"]:
        row = by_id.get(error["id"])
        if row is None:
            continue
        last = row.get("lastAttemptAt") or row.get("checkedAt")
        if last and dt(run_at) < dt(last):
            continue
        row.update(status="unverified", lastAttemptAt=run_at,
                   lastError=error.get("stage", "seat-map check") + ": " + error["error"])
    active = []
    for row in by_id.values():
        if departure(row) <= now:
            row.update(status="departed", archivedAt=now.isoformat().replace("+00:00","Z"))
            archive[row["id"]] = row
        else:
            row.setdefault("status", "available" if (row.get("count") or 0) > 0 else
                           "sold_out" if row.get("count") == 0 else "unverified")
            active.append(row)
    snapshot["rows"] = active
    snapshot["archived"] = list(archive.values())
    snapshot["lastRunAt"] = run_at
    if changed:
        snapshot["updatedAt"] = now.isoformat().replace("+00:00","Z")
    snapshot["note"] = (f"{changed} verified Paytm seat maps saved; {len(batch['errors'])} failed checks. "
                        f"{len(active)} future services; {len(archive)} departed archived. "
                        "Unverified fares are retained as last known, not current.")
    return changed

if __name__ == "__main__":
    p = Path("snapshot.json")
    snapshot = json.loads(p.read_text(encoding="utf-8"))
    batch = json.loads(Path("bus_snapshot.json").read_text(encoding="utf-8"))
    changed = merge(snapshot, batch)
    p.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(f"Persisting {changed} observations; {len(batch['errors'])} failures; {len(snapshot['rows'])} future services")
