"""Explicit local CLI. Run from the repository using python -m runtime."""
import argparse
import json
from pathlib import Path
import sys

from runtime.contracts import validate_payload
from runtime.memory import MemoryStore
from runtime.evaluation import metrics, compare, professional_assessment
from runtime.providers.bounded import responses_provider
from runtime.tools.operations import workspace_path
from runtime.workflow.budget import Budget
from runtime.workflow.project import ProjectAdapter
from runtime.workflow.store import ExecutionError
from runtime.workflow.retention import archive, restore
from runtime.workflows.prd.runner import run, finalize
from runtime.trial import review_packet


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate")
    validate.add_argument("schema_id")
    validate.add_argument("input")
    prd = commands.add_parser("prd")
    prd.add_argument("--input", required=True, help="Workspace-relative JSON request")
    prd.add_argument("--candidate")
    prd.add_argument("--run-id")
    prd.add_argument("--model")
    prd.add_argument("--provider", choices=["deepseek", "openai"], default="deepseek")
    prd.add_argument("--allow-network", action="store_true")
    prd.add_argument("--memory-user", help="Opt in to scoped approved-memory retrieval")
    commands.add_parser("status").add_argument("run_id")
    commands.add_parser("trial-review").add_argument("run_id")
    finish = commands.add_parser("finalize")
    finish.add_argument("run_id")
    finish.add_argument("--receipt", required=True)
    receipt = commands.add_parser("receipt")
    receipt.add_argument("--structured", required=True)
    receipt.add_argument("--rendered", required=True)
    commands.add_parser("reconcile-submission").add_argument("operation_id")
    retention = commands.add_parser("l2-archive")
    retention.add_argument("--retention-days", type=int, default=7)
    retention.add_argument("--apply", action="store_true")
    commands.add_parser("l2-restore").add_argument("path", help="Original workspace-relative temporary output path")
    evaluation = commands.add_parser("evaluate")
    evaluation.add_argument("--input", required=True)
    evaluation_mode = evaluation.add_mutually_exclusive_group()
    evaluation_mode.add_argument("--compare", action="store_true")
    evaluation_mode.add_argument("--assessment", action="store_true")
    conversation = commands.add_parser("conversation")
    conversation.add_argument("--user", required=True)
    conversation.add_argument("--project", required=True)
    conversation.add_argument("--session", required=True)
    conversation.add_argument("action", choices=["save", "show", "delete"])
    conversation.add_argument("--input")
    memory = commands.add_parser("memory")
    memory.add_argument("--user", required=True)
    memory.add_argument("--project", required=True)
    memory.add_argument("action", choices=["list", "show", "search", "propose", "approve", "edit", "invalidate", "delete", "cleanup", "copy-preference"])
    memory.add_argument("--id")
    memory.add_argument("--input", help="Workspace-relative JSON for propose/approve/edit")
    memory.add_argument("--query", default="")
    memory.add_argument("--target-root")
    memory.add_argument("--target-project")
    memory.add_argument("--reviewer")
    memory.add_argument("--approved-sha256")
    args = parser.parse_args(argv)
    try:
        root = Path(args.root).resolve(strict=True)
        def load(relative):
            path = workspace_path(root, relative)
            if path.stat().st_size > 1048576:
                raise ValueError("Input request exceeds 1 MiB")
            return json.loads(path.read_text(encoding="utf-8"))
        if args.command == "validate":
            result = validate_payload(args.schema_id, load(args.input))
            code = 0 if result["valid"] else 1
        elif args.command == "prd":
            request = load(args.input)
            if set(request) - {"task", "references", "brief", "budget", "mode", "baseline", "review_feedback"}:
                raise ValueError("Unknown PRD request field")
            budget = Budget(**request.get("budget", {}))
            provider = responses_provider(root, args.model, args.allow_network, provider=args.provider) if args.model else None
            result = run(root, request["task"], request["references"], request["brief"], provider=provider,
                         candidate=args.candidate, baseline=request.get("baseline"), mode=request.get("mode", "EXECUTE"),
                         budget=budget, run_id=args.run_id, memory_user=args.memory_user, review_feedback=request.get("review_feedback"))
            code = 0 if result["status"] in {"WAITING_REVIEW", "COMPLETED"} else 1
        elif args.command == "reconcile-submission":
            result = ProjectAdapter(root).reconcile_submission(args.operation_id)
            code = 0
        elif args.command == "trial-review":
            result = review_packet(root, args.run_id)
            code = 0
        elif args.command == "l2-archive":
            result = archive(root, args.retention_days, args.apply)
            code = 0
        elif args.command == "l2-restore":
            result = restore(root, args.path)
            code = 0
        elif args.command == "finalize":
            result = finalize(root, args.run_id, args.receipt)
            code = 0
        elif args.command == "receipt":
            result = {"receipt_id": ProjectAdapter(root).receipt(args.structured, "PRD@1.0", args.rendered)}
            code = 0
        elif args.command == "evaluate":
            document = load(args.input)
            result = professional_assessment(document) if args.assessment else compare(document["baseline"], document["candidate"]) if args.compare else metrics(document["runs"])
            code = 0
        elif args.command == "conversation":
            store = MemoryStore(workspace_path(root, ".ai-product/executor/memory.sqlite"), args.user, args.project)
            if args.action == "save":
                if not args.input:
                    raise ValueError("--input is required")
                document = load(args.input)
                store.save_conversation(args.session, document["task_id"], document["messages"])
                result = {"saved": args.session}
            elif args.action == "delete":
                store.delete_conversation(args.session)
                result = {"deleted": args.session}
            else:
                result = store.conversation(args.session)
            code = 0
        elif args.command == "status":
            result = ProjectAdapter(root).store.load(args.run_id)[0]
            code = 0
        else:
            store = MemoryStore(workspace_path(root, ".ai-product/executor/memory.sqlite"), args.user, args.project)
            action = args.action
            if action in {"show", "approve", "edit", "invalidate", "delete", "copy-preference"} and not args.id:
                raise ValueError("--id is required")
            if action in {"propose", "approve", "edit"} and not args.input:
                raise ValueError("--input is required")
            if action == "list":
                result = store.list()
            elif action == "show":
                result = store.show(args.id)
            elif action == "search":
                result = store.search(args.query)
            elif action == "propose":
                result = {"id": store.propose(**load(args.input))}
            elif action == "approve":
                store.approve(args.id, **load(args.input))
                result = store.show(args.id)
            elif action == "edit":
                result = {"id": store.edit(args.id, **load(args.input))}
            elif action == "invalidate":
                store.invalidate(args.id)
                result = {"invalidated": args.id}
            elif action == "delete":
                result = store.delete(args.id)
            elif action == "copy-preference":
                if not all([args.target_root, args.target_project, args.reviewer, args.approved_sha256]):
                    raise ValueError("Explicit target root/project, reviewer and approved hash required")
                import yaml
                target_root = Path(args.target_root).resolve(strict=True)
                manifest = yaml.safe_load(workspace_path(target_root, ".ai-product/manifest.yaml").read_text(encoding="utf-8"))
                source_manifest = yaml.safe_load(workspace_path(root, ".ai-product/manifest.yaml").read_text(encoding="utf-8"))
                if manifest["project_id"] != args.target_project or source_manifest["project_id"] != args.project or root == target_root:
                    raise ValueError("Project scope must match initialized source and destination")
                target = MemoryStore(workspace_path(target_root, ".ai-product/executor/memory.sqlite"), args.user, args.target_project)
                result = {"id": store.copy_preference(args.id, target, args.reviewer, args.approved_sha256), "trust": "CANDIDATE"}
            else:
                result = {"expired": store.cleanup()}
            code = 0
        print(json.dumps({"ok": code == 0, "result": result}, ensure_ascii=False))
        return code
    except (ExecutionError, ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({"ok": False, "error": {"code": getattr(exc, "code", "INPUT_INVALID"), "message": str(exc)}}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
