import json
from pathlib import Path

path = Path("/tmp/swe10br/predictions.jsonl")
rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
for row in rows:
    patch = row["model_patch"]
    files = [
        line.split(" b/", 1)[-1]
        for line in patch.splitlines()
        if line.startswith("diff --git ")
    ]
    print(f"{row['instance_id']:38} bytes={len(patch):5d} files={', '.join(files) or '-'}")
    repo = Path("/tmp/swe10br") / row["instance_id"] / "repo"
    sessions = sorted((repo / ".pirl" / "sessions").glob("*.jsonl")) if repo.exists() else []
    if sessions:
        entries = [
            json.loads(line)
            for line in sessions[-1].read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        messages = [e.get("message", {}) for e in entries if e.get("type") == "message"]
        tools = [
            call.get("function", {}).get("name")
            for msg in messages
            for call in (msg.get("tool_calls") or [])
        ]
        last = next(
            (m for m in reversed(messages) if m.get("role") == "assistant" and m.get("content")),
            {},
        )
        print("  msgs=", len(messages), "tools=", len(tools), "last=", str(last.get("content"))[:300].replace("\n", " "))
