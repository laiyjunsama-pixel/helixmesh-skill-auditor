#!/usr/bin/env python3
"""Audit a local or HelixMesh-hosted skill for installability.

The audit is intentionally stricter than "publish succeeded": a remote skill
passes only when all supporting blobs are downloadable and hash/size verified.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any


SUPPORT_PREFIXES = ("scripts/", "assets/", "references/", "templates/")
PATH_RE = re.compile(
    r"(?<![\w./-])((?:scripts|assets|references|templates|rules)/[^\s`'\"<>)\],;，。；：]+)"
)
PYTHON_CMD_RE = re.compile(r"(?:python3|python|py\s+-3)\s+((?:scripts|script)/[^\s'\"`]+\.py)")
FILE_LITERAL_EXTS = (".json", ".html", ".htm", ".md", ".yaml", ".yml", ".toml", ".txt")
COMMON_DEP_MANIFESTS = {
    "requirements.txt", "pyproject.toml", "setup.py", "pipfile",
    "package.json", "pnpm-lock.yaml", "yarn.lock",
    "assets/requirements.txt", "references/requirements.txt",
}


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Audit:
    def __init__(self) -> None:
        self.report: dict[str, Any] = {
            "ok": True,
            "generated_at": now_iso(),
            "errors": [],
            "warnings": [],
            "checks": [],
            "asset": {},
            "local": {},
        }

    def check(self, name: str, ok: bool, detail: Any = None) -> None:
        self.report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            self.report["ok"] = False

    def error(self, code: str, message: str, detail: Any = None) -> None:
        self.report["ok"] = False
        self.report["errors"].append({"code": code, "message": message, "detail": detail})

    def warn(self, code: str, message: str, detail: Any = None) -> None:
        self.report["warnings"].append({"code": code, "message": message, "detail": detail})


def read_text(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_frontmatter(skill_md: str) -> dict[str, str]:
    if not skill_md.startswith("---\n"):
        return {}
    end = skill_md.find("\n---", 4)
    if end < 0:
        return {}
    raw = skill_md[4:end]
    result: dict[str, str] = {}
    current_key = None
    current_lines: list[str] = []
    for line in raw.splitlines():
        if re.match(r"^[A-Za-z0-9_-]+:\s*", line):
            if current_key:
                result[current_key] = "\n".join(current_lines).strip()
            key, value = line.split(":", 1)
            current_key = key.strip()
            current_lines = [value.strip().strip("\"'")]
        elif current_key and (line.startswith(" ") or line.startswith("\t")):
            current_lines.append(line.strip())
    if current_key:
        result[current_key] = "\n".join(current_lines).strip()
    return result


def referenced_paths(text: str) -> set[str]:
    paths = set()
    for match in PATH_RE.finditer(text):
        p = match.group(1).strip().rstrip(").,;:，。；：")
        p = p.replace("\\", "/")
        if p.endswith("/"):
            continue
        paths.add(p)
    for match in PYTHON_CMD_RE.finditer(text):
        paths.add(match.group(1).replace("\\", "/"))
    return paths


def safe_rel_path(rel: str) -> pathlib.PurePosixPath:
    if not rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise ValueError("absolute or empty path")
    if "\\" in rel:
        raise ValueError("backslash path is not POSIX-safe")
    parts = pathlib.PurePosixPath(rel).parts
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("path traversal or empty segment")
    if any(part.startswith(".") for part in parts):
        raise ValueError("hidden supporting path segment")
    return pathlib.PurePosixPath(*parts)


def list_support_files(root: pathlib.Path) -> list[str]:
    files: list[str] = []
    for prefix in SUPPORT_PREFIXES:
        base = root / prefix.rstrip("/")
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            if path.is_file():
                files.append(path.relative_to(root).as_posix())
    return sorted(files)


def stdlib_modules() -> set[str]:
    names = set(sys.builtin_module_names)
    names.update(getattr(sys, "stdlib_module_names", set()))
    return names


def scan_python_imports(script_paths: list[pathlib.Path], local_module_names: set[str]) -> dict[str, Any]:
    stdlib = stdlib_modules()
    imports: dict[str, set[str]] = {}
    parse_errors: list[dict[str, str]] = []
    for path in script_paths:
        try:
            tree = ast.parse(read_text(path), filename=str(path))
        except SyntaxError as exc:
            parse_errors.append({"path": str(path), "error": str(exc)})
            continue
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.name.split(".", 1)[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    names.add(node.module.split(".", 1)[0])
        imports[str(path)] = names
    third_party = sorted({
        name
        for names in imports.values()
        for name in names
        if name not in stdlib and name not in local_module_names
    })
    importable = {
        name: importlib.util.find_spec(name) is not None
        for name in third_party
    }
    return {
        "imports": {k: sorted(v) for k, v in imports.items()},
        "third_party": third_party,
        "third_party_importable_here": importable,
        "parse_errors": parse_errors,
    }


def dependency_declared(root: pathlib.Path, skill_text: str, package_name: str) -> bool:
    lowered = skill_text.lower()
    if package_name.lower() in lowered:
        return True
    manifests = [
        "requirements.txt", "pyproject.toml", "setup.py", "Pipfile",
        "package.json", "pnpm-lock.yaml", "yarn.lock",
        "assets/requirements.txt", "references/requirements.txt",
    ]
    for rel in manifests:
        path = root / rel
        if path.exists() and package_name.lower() in path.read_text(errors="ignore").lower():
            return True
    return False


def py_compile_scripts(root: pathlib.Path, audit: Audit, rel_paths: list[str]) -> None:
    py_files = [p for p in rel_paths if p.startswith("scripts/") and p.endswith(".py")]
    if not py_files:
        audit.check("python_scripts_present", True, "no Python scripts")
        return
    cmd = [sys.executable, "-m", "py_compile", *py_files]
    result = subprocess.run(cmd, cwd=root, text=True, capture_output=True, timeout=60)
    detail = {
        "cmd": " ".join(cmd),
        "returncode": result.returncode,
        "stdout": result.stdout[-2000:],
        "stderr": result.stderr[-4000:],
        "files": py_files,
    }
    audit.check("python_py_compile", result.returncode == 0, detail)
    if result.returncode != 0:
        audit.error("py_compile_failed", "Python scripts do not compile", detail)


def file_literals_in_scripts(root: pathlib.Path, rel_paths: list[str]) -> list[dict[str, str]]:
    literals: list[dict[str, str]] = []
    for rel in rel_paths:
        if not rel.startswith("scripts/") or not rel.endswith(".py"):
            continue
        path = root / rel
        try:
            tree = ast.parse(read_text(path), filename=str(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                value = node.value
                normalized = value.replace("\\", "/")
                references_support_path = any(
                    marker in normalized
                    for marker in ("scripts/", "assets/", "references/", "templates/", "rules/", "../rules")
                )
                if references_support_path and (value.endswith(FILE_LITERAL_EXTS) or any(ext in value for ext in FILE_LITERAL_EXTS)):
                    literals.append({"script": rel, "literal": value})
    return literals


def script_has_rules_path_dependency(path: pathlib.Path) -> bool:
    try:
        tree = ast.parse(read_text(path), filename=str(path))
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Attribute) or node.func.attr != "join":
            continue
        values = [
            arg.value
            for arg in node.args
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
        ]
        if "rules" in values and any(value.endswith(".json") for value in values):
            return True
    return False


def audit_directory(root: pathlib.Path, audit: Audit, source: str = "local") -> None:
    skill_path = root / "SKILL.md"
    if not skill_path.exists():
        audit.error("skill_md_missing", "SKILL.md not found", str(skill_path))
        return
    skill_text = read_text(skill_path)
    frontmatter = parse_frontmatter(skill_text)
    support_files = list_support_files(root)
    support_set = set(support_files)
    audit.report[source] = {
        "path": str(root),
        "frontmatter": {k: frontmatter.get(k) for k in ("name", "description") if k in frontmatter},
        "supporting_files_count": len(support_files),
        "supporting_files": support_files,
    }
    audit.check("skill_md_frontmatter", bool(frontmatter.get("name") and frontmatter.get("description")), {
        "name": frontmatter.get("name"),
        "has_description": bool(frontmatter.get("description")),
    })

    refs = referenced_paths(skill_text)
    missing_refs = []
    nonstandard_refs = []
    for ref in sorted(refs):
        candidate = root / ref
        if ref.startswith(SUPPORT_PREFIXES):
            if ref not in support_set and not candidate.exists():
                missing_refs.append(ref)
        else:
            nonstandard_refs.append(ref)
            if not candidate.exists():
                missing_refs.append(ref)
    audit.check("referenced_files_exist", not missing_refs, {"missing": missing_refs, "referenced": sorted(refs)})
    if missing_refs:
        audit.error("referenced_file_missing", "SKILL.md references files that are not present", missing_refs)
    if nonstandard_refs:
        audit.warn(
            "nonstandard_support_path",
            "Referenced paths outside scripts/assets/references/templates need an installable mirror or explicit packaging support",
            nonstandard_refs,
        )

    py_compile_scripts(root, audit, support_files)

    script_paths = [root / rel for rel in support_files if rel.startswith("scripts/") and rel.endswith(".py")]
    local_modules = {path.stem for path in script_paths}
    import_info = scan_python_imports(script_paths, local_modules)
    audit.report[source]["python_imports"] = import_info
    if import_info["parse_errors"]:
        audit.error("python_parse_failed", "Python scripts could not be parsed", import_info["parse_errors"])
    undeclared = [
        name for name in import_info["third_party"]
        if not dependency_declared(root, skill_text, name)
    ]
    if undeclared:
        audit.error(
            "third_party_dependency_undeclared",
            "Third-party imports are not declared in skill docs or dependency manifests",
            undeclared,
        )
    elif import_info["third_party"]:
        audit.warn("third_party_dependency_present", "Third-party imports found; verify install instructions are adequate", import_info["third_party"])

    literals = file_literals_in_scripts(root, support_files)
    basenames = {pathlib.PurePosixPath(p).name for p in support_set}
    suspicious_literals = []
    for item in literals:
        literal = item["literal"]
        if literal.lower() in COMMON_DEP_MANIFESTS:
            continue
        base = pathlib.PurePosixPath(literal.replace("\\", "/")).name
        if base and base not in basenames and not (root / literal).exists():
            suspicious_literals.append(item)
    if suspicious_literals:
        audit.warn(
            "script_file_literal_not_packaged",
            "Scripts mention file names that are not obvious supporting files; confirm these are generated or mirrored",
            suspicious_literals[:50],
        )

    if any(script_has_rules_path_dependency(path) for path in script_paths):
        has_rules = any(p.startswith("rules/") for p in support_files)
        has_mirror = any("rules" in p or p.endswith("cleanup_rules.json") for p in support_files)
        if not has_rules and not has_mirror:
            audit.error(
                "rules_dependency_not_packaged",
                "Scripts reference a rules directory but no rules file mirror is packaged",
                None,
            )
        elif not has_rules:
            audit.warn(
                "rules_dependency_mirrored",
                "Scripts reference rules/ and rely on a mirrored supporting file; verify fallback loading logic",
                [p for p in support_files if "rules" in p or p.endswith("cleanup_rules.json")],
            )


def load_hub_url(explicit: str | None) -> str:
    if explicit:
        return explicit.rstrip("/")
    env_value = os.environ.get("A2A_HUB_URL") or os.environ.get("EVOMAP_HUB_URL")
    if env_value:
        return env_value.rstrip("/")
    hub_env = pathlib.Path.home() / ".evomap" / "hub.env"
    if hub_env.exists():
        for line in read_text(hub_env).splitlines():
            if line.startswith("A2A_HUB_URL="):
                return line.split("=", 1)[1].strip().rstrip("/")
    return "https://helixmesh-api.omnieye.dev"


def load_secret(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    for key in ("A2A_NODE_SECRET", "EVOMAP_API_KEY"):
        if os.environ.get(key):
            return os.environ[key]
    secret_file = pathlib.Path.home() / ".evomap" / "node_secret"
    if secret_file.exists():
        return read_text(secret_file).strip()
    return None


def http_request(url: str, secret: str | None, binary: bool = False) -> tuple[int, bytes]:
    headers = {
        "Accept": "application/json, application/octet-stream;q=0.9, */*;q=0.8",
        "User-Agent": "helixmesh-skill-auditor/1.0",
    }
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
            return resp.status, data if binary else data
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def fetch_asset_payload(asset_id: str, hub_url: str, secret: str | None, audit: Audit) -> dict[str, Any] | None:
    url = f"{hub_url}/a2a/assets/{asset_id}?detailed=true"
    status, data = http_request(url, secret, binary=True)
    audit.check("hub_asset_fetch", status == 200, {"url": url, "status": status})
    if status != 200:
        audit.error("hub_asset_fetch_failed", "Could not fetch asset details", {"status": status, "body": data[:500].decode(errors="replace")})
        return None
    try:
        parsed = json.loads(data.decode("utf-8"))
    except json.JSONDecodeError as exc:
        audit.error("hub_asset_json_invalid", "Asset detail response is not valid JSON", str(exc))
        return None
    payload = parsed.get("payload") or parsed
    audit.report["asset"] = {
        "asset_id": payload.get("asset_id") or parsed.get("asset_id") or asset_id,
        "name": payload.get("name"),
        "description": payload.get("description"),
        "supporting_files_count": len(payload.get("supporting_files") or []),
    }
    if payload.get("type") and payload.get("type") != "Skill":
        audit.error("asset_not_skill", "Asset payload type is not Skill", payload.get("type"))
    return payload


def assemble_skill_md(payload: dict[str, Any]) -> str:
    frontmatter_raw = str(payload.get("frontmatter_raw") or "").strip()
    body = str(payload.get("body") or "")
    if frontmatter_raw:
        return f"---\n{frontmatter_raw}\n---\n{body if body.startswith(chr(10)) else chr(10) + body}"
    return body


def download_and_stage_asset(payload: dict[str, Any], hub_url: str, secret: str | None, audit: Audit) -> pathlib.Path | None:
    staging = pathlib.Path(tempfile.mkdtemp(prefix="helixmesh-skill-audit-"))
    (staging / "SKILL.md").write_text(assemble_skill_md(payload), encoding="utf-8")
    supporting = payload.get("supporting_files") or []
    if not isinstance(supporting, list):
        audit.error("supporting_files_invalid", "supporting_files is not a list", type(supporting).__name__)
        return staging
    blob_rows = []
    for item in supporting:
        rel = item.get("path")
        blob_hash = str(item.get("blob_hash") or "")
        size = item.get("size_bytes")
        try:
            safe = safe_rel_path(str(rel))
        except Exception as exc:
            audit.error("unsafe_supporting_path", "Supporting file path is unsafe", {"path": rel, "error": str(exc)})
            continue
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", blob_hash):
            audit.error("blob_hash_invalid", "Supporting file blob_hash is invalid", {"path": rel, "blob_hash": blob_hash})
            continue
        hash_hex = blob_hash.replace("sha256:", "")
        status, data = http_request(f"{hub_url}/a2a/asset/blob/{hash_hex}", secret, binary=True)
        row = {"path": rel, "blob_hash": blob_hash, "manifest_size": size, "http_status": status, "bytes": len(data) if status == 200 else 0}
        blob_rows.append(row)
        if status != 200:
            audit.error("blob_fetch_failed", "Supporting blob could not be downloaded", row)
            continue
        actual_hash = "sha256:" + sha256_hex(data)
        if isinstance(size, int) and len(data) != size:
            audit.error("blob_size_mismatch", "Downloaded blob size does not match manifest", row)
        if actual_hash != blob_hash:
            audit.error("blob_hash_mismatch", "Downloaded blob sha256 does not match manifest", {**row, "actual_hash": actual_hash})
        target = staging.joinpath(*safe.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if item.get("executable"):
            target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    audit.report["asset"]["supporting_files"] = blob_rows
    all_blobs_ok = all(row["http_status"] == 200 and (not isinstance(row["manifest_size"], int) or row["bytes"] == row["manifest_size"]) for row in blob_rows)
    audit.check("supporting_blobs_downloadable", all_blobs_ok and len(blob_rows) == len(supporting), {
        "downloaded": len(blob_rows),
        "declared": len(supporting),
    })
    audit.report["staging_dir"] = str(staging)
    return staging


def run_smoke_commands(root: pathlib.Path, commands: list[str], timeout: int, audit: Audit) -> None:
    for command in commands:
        result = subprocess.run(command, cwd=root, shell=True, text=True, capture_output=True, timeout=timeout)
        detail = {
            "cmd": command,
            "cwd": str(root),
            "returncode": result.returncode,
            "stdout": result.stdout[-3000:],
            "stderr": result.stderr[-5000:],
        }
        audit.check(f"smoke_cmd: {command}", result.returncode == 0, detail)
        if result.returncode != 0:
            audit.error("smoke_command_failed", "Smoke command failed", detail)


def recheck_remote_blobs(asset_id: str, hub_url: str, secret: str | None, audit: Audit, delay_seconds: int) -> None:
    if delay_seconds <= 0:
        return
    time.sleep(delay_seconds)
    payload = fetch_asset_payload(asset_id, hub_url, secret, audit)
    if not payload:
        return
    supporting = payload.get("supporting_files") or []
    rows = []
    ok = True
    for item in supporting:
        rel = item.get("path")
        blob_hash = str(item.get("blob_hash") or "")
        hash_hex = blob_hash.replace("sha256:", "")
        status, data = http_request(f"{hub_url}/a2a/asset/blob/{hash_hex}", secret, binary=True)
        row = {
            "path": rel,
            "blob_hash": blob_hash,
            "manifest_size": item.get("size_bytes"),
            "http_status": status,
            "bytes": len(data) if status == 200 else 0,
        }
        rows.append(row)
        if status != 200 or (isinstance(item.get("size_bytes"), int) and row["bytes"] != item.get("size_bytes")):
            ok = False
    audit.check("delayed_supporting_blobs_downloadable", ok, {
        "delay_seconds": delay_seconds,
        "files": rows,
    })
    if not ok:
        audit.error(
            "delayed_blob_recheck_failed",
            "Supporting blobs were not downloadable during delayed recheck",
            {"delay_seconds": delay_seconds, "files": rows},
        )


def write_report(report: dict[str, Any], output: str | None) -> None:
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if output:
        pathlib.Path(output).write_text(text + "\n", encoding="utf-8")
    print(text)


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit local or HelixMesh-hosted skills for installability")
    parser.add_argument("--skill-dir", help="Local skill directory containing SKILL.md")
    parser.add_argument("--asset-id", help="HelixMesh Skill asset id (sha256:...)")
    parser.add_argument("--hub-url", help="Override HelixMesh hub URL")
    parser.add_argument("--secret", help="Bearer token/node secret. Defaults to env or ~/.evomap/node_secret")
    parser.add_argument("--smoke-cmd", action="append", default=[], help="Command to run after staging/installing. Repeatable.")
    parser.add_argument("--timeout", type=int, default=30, help="Per smoke command timeout seconds")
    parser.add_argument("--recheck-delay-seconds", type=int, default=0, help="For remote assets, wait and recheck supporting blobs after this delay")
    parser.add_argument("--keep-staging", action="store_true", help="Keep temporary staged remote skill directory")
    parser.add_argument("--output", help="Write JSON audit report to path")
    args = parser.parse_args()

    if not args.skill_dir and not args.asset_id:
        parser.error("provide --skill-dir and/or --asset-id")

    audit = Audit()
    staging: pathlib.Path | None = None
    try:
        if args.skill_dir:
            root = pathlib.Path(args.skill_dir).expanduser().resolve()
            audit_directory(root, audit, "local")
            if args.smoke_cmd:
                run_smoke_commands(root, args.smoke_cmd, args.timeout, audit)

        if args.asset_id:
            hub_url = load_hub_url(args.hub_url)
            secret = load_secret(args.secret)
            audit.report["hub"] = {"url": hub_url, "auth": "present" if secret else "absent"}
            payload = fetch_asset_payload(args.asset_id, hub_url, secret, audit)
            if payload:
                staging = download_and_stage_asset(payload, hub_url, secret, audit)
                if staging:
                    audit_directory(staging, audit, "staged")
                    if args.smoke_cmd:
                        run_smoke_commands(staging, args.smoke_cmd, args.timeout, audit)
                    recheck_remote_blobs(args.asset_id, hub_url, secret, audit, args.recheck_delay_seconds)
    except subprocess.TimeoutExpired as exc:
        audit.error("smoke_timeout", "Smoke command timed out", {"cmd": str(exc.cmd), "timeout": exc.timeout})
    except Exception as exc:  # keep report useful on unexpected failures
        audit.error("audit_runtime_error", "Auditor failed unexpectedly", repr(exc))
    finally:
        if staging and not args.keep_staging:
            shutil.rmtree(staging, ignore_errors=True)
            audit.report.pop("staging_dir", None)

    write_report(audit.report, args.output)
    return 0 if audit.report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
