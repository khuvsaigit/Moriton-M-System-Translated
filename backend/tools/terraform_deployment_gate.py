"""Create a policy-checked saved Terraform plan and apply only that approved artifact."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from terraform_plan_policy import PolicyError, check_plan


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def manifest_is_approved(path: Path, environment: str) -> dict:
    manifest = json.loads(path.read_text())
    if manifest.get("approval_status") != "APPROVED":
        raise PolicyError("manifest approval_status must be APPROVED before planning")
    if manifest.get("approved_by") in (None, "") or manifest.get("approved_at") in (None, ""):
        raise PolicyError("manifest must record approved_by and approved_at")
    if environment not in (manifest.get("environments") or {}):
        raise PolicyError(f"manifest has no environment policy for {environment}")
    return manifest


def run(command: Sequence[str], cwd: Path, capture: bool = False) -> str:
    print("+", " ".join(command), flush=True)
    result = subprocess.run(command, cwd=cwd, check=False, text=True, capture_output=capture)
    if result.returncode:
        if capture and result.stdout:
            sys.stdout.write(result.stdout)
        if capture and result.stderr:
            sys.stderr.write(result.stderr)
        raise subprocess.CalledProcessError(result.returncode, command)
    return result.stdout if capture else ""


def prepare(args: argparse.Namespace) -> None:
    os.umask(0o077)
    workdir = args.directory.resolve()
    manifest_path = args.manifest.resolve()
    output_dir = args.output_dir.resolve()
    manifest = manifest_is_approved(manifest_path, args.environment)
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(output_dir, 0o700)
    plan_path = output_dir / "approved.tfplan"
    plan_json_path = output_dir / "plan.json"
    command = ["terraform", "plan", "-input=false", f"-out={plan_path}"]
    for var_file in args.var_file:
        command.append(f"-var-file={var_file}")

    # Terraform init is an explicit prerequisite; validate runs before plan as required by the gate.
    run(["terraform", "validate", "-no-color"], workdir)
    run(command, workdir)
    plan_json = run(["terraform", "show", "-json", str(plan_path)], workdir, capture=True)
    plan_json_path.write_text(plan_json)
    os.chmod(plan_path, 0o600)
    os.chmod(plan_json_path, 0o600)
    plan = json.loads(plan_json)
    summary = check_plan(plan, manifest, args.environment)
    plan_hash = sha256_file(plan_path)
    metadata = {
        "environment": args.environment,
        "plan_file": plan_path.name,
        "plan_sha256": plan_hash,
        "manifest_path": str(manifest_path),
        "manifest_sha256": sha256_file(manifest_path),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "summary": summary,
    }
    metadata_path = output_dir / "plan-metadata.json"
    metadata_path.write_text(json.dumps(metadata, indent=2) + "\n")
    os.chmod(metadata_path, 0o600)
    print("Policy checks passed:")
    for line in summary:
        print(f"  {line}")
    print(f"Plan SHA-256: {plan_hash}")
    print(f"Plan artifact: {plan_path}")
    print("Obtain client approval for this exact hash before running the apply command.")


def apply_approved(args: argparse.Namespace) -> None:
    workdir = args.directory.resolve()
    manifest_path = args.manifest.resolve()
    output_dir = args.output_dir.resolve()
    approval_path = args.approval.resolve()
    manifest = manifest_is_approved(manifest_path, args.environment)
    metadata = json.loads((output_dir / "plan-metadata.json").read_text())
    approval = json.loads(approval_path.read_text())
    plan_path = output_dir / metadata["plan_file"]
    if metadata.get("environment") != args.environment or approval.get("environment") != args.environment:
        raise PolicyError("environment in plan metadata, approval, and command must match")
    manifest_hash = sha256_file(manifest_path)
    if metadata.get("manifest_sha256") != manifest_hash or approval.get("manifest_sha256") != manifest_hash:
        raise PolicyError("manifest changed after the plan or approval; prepare and approve a new plan")
    if approval.get("approval_status") != "APPROVED":
        raise PolicyError("approval record must have approval_status APPROVED")
    for field in ("approved_by", "approved_at", "approval_reference"):
        if not approval.get(field):
            raise PolicyError(f"approval record is missing {field}")
    actual_hash = sha256_file(plan_path)
    if actual_hash != metadata.get("plan_sha256") or actual_hash != approval.get("plan_sha256"):
        raise PolicyError("saved plan SHA-256 differs from the plan approved by the client")
    # Re-render policy input from the exact saved plan. Do not trust a JSON artifact
    # that may have been edited separately from the plan file after approval.
    plan_json = run(["terraform", "show", "-json", str(plan_path)], workdir, capture=True)
    check_plan(json.loads(plan_json), manifest, args.environment)
    print(f"Approved plan hash rechecked: {actual_hash}")
    # Passing the saved plan path applies those exact planned operations; no new plan is generated.
    run(["terraform", "apply", "-input=false", str(plan_path)], workdir)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("prepare", "apply"):
        sub = commands.add_parser(name)
        sub.add_argument("--directory", type=Path, required=True, help="Terraform root module directory")
        sub.add_argument("--manifest", type=Path, required=True, help="client-approved manifest JSON")
        sub.add_argument("--environment", required=True, help="environment key in the manifest")
        sub.add_argument("--output-dir", type=Path, required=True, help="private directory for saved plan artifacts")
        if name == "prepare":
            sub.add_argument("--var-file", action="append", default=[], help="Terraform variable file; may be repeated")
            sub.set_defaults(func=prepare)
        else:
            sub.add_argument("--approval", type=Path, required=True, help="approval JSON binding the plan and manifest hashes")
            sub.set_defaults(func=apply_approved)
    return root


def main() -> int:
    args = parser().parse_args()
    try:
        args.func(args)
    except (OSError, json.JSONDecodeError, PolicyError, subprocess.CalledProcessError, KeyError) as exc:
        print(f"Deployment gate failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
