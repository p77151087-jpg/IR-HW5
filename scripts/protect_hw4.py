"""Read-only source snapshot. Never writes into the protected project."""
import argparse
import hashlib
import json
import os
from pathlib import Path


def snapshot(root):
    root = Path(root).resolve()
    files = {}
    for current, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in {".git", "__pycache__", ".pytest_cache", "tmp"})
        for name in sorted(names):
            path = Path(current) / name
            relative = path.relative_to(root).as_posix()
            stat = path.stat()
            item = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
            if not relative.startswith(".venv/"):
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    while chunk := stream.read(2 * 1024 * 1024):
                        digest.update(chunk)
                item["sha256"] = digest.hexdigest()
            files[relative] = item
    return {"root": str(root), "files": files,
            "policy": "All non-cache project files hashed; .venv metadata checked. .git, tmp, __pycache__, .pytest_cache excluded."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=r"C:\成大專案\IR-HW4")
    parser.add_argument("--output", required=True)
    parser.add_argument("--compare")
    args = parser.parse_args()
    result = snapshot(args.root)
    if args.compare:
        before = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        result["unchanged"] = result["files"] == before["files"]
        result["differences"] = [name for name in sorted(set(before["files"]) | set(result["files"]))
                                 if before["files"].get(name) != result["files"].get(name)]
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"files": len(result["files"]), "unchanged": result.get("unchanged"),
                      "differences": result.get("differences", [])}, ensure_ascii=False))
    if result.get("unchanged") is False:
        raise SystemExit(1)
