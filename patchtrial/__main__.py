"""Run or screen-share the local PatchTrial demo."""
import argparse
import asyncio
from hashlib import sha256
import itertools
import json
import os
from pathlib import Path
import stat
import sys
import time

from .engine import run_trial
from .fixtures import CASES, approve, propose


def run_case(case):
    proposal = propose(case)
    return asyncio.run(run_trial(approve(proposal, proposal.digest)))


def describe(result):
    print(f"PatchTrial | {result['case_id']} | {result['status']} | {result['mode']}")
    for run in result["runs"]:
        print(f"{run['build']:>10}  {run['verdict']:<15}  HTTP {run['http_statuses']}  "
              f"workspaces={run['state']['workspace_count']}  active={run['state']['active_count']}  "
              f"healthy_control={'pass' if run['control_passed'] else 'fail'}")
        print(f"{'':>12}{run['reason']}")
    for job in result["triage"]:
        print(f"{job['job_id']}  {job['decision']}  {job['reason']}")
    for line in result["notes"]:
        print(f"· {line}")


def candidate_command(args):
    from .candidate_git import review_commits
    from .candidate_trial import run_candidate_trial

    review = review_commits(args.repo, args.base, args.candidate, args.case)
    if args.action == "review":
        print(json.dumps(review.describe(), indent=2))
        return 0
    if args.draft_pr is not None and (args.draft_pr.exists() or args.draft_pr.is_symlink()):
        raise ValueError("Draft path already exists; choose a new file")
    result = asyncio.run(run_candidate_trial(review, args.reviewed_sha256))
    if result["status"] == "VERIFIED" and args.draft_pr is not None:
        from .candidate_report import draft_markdown

        text = draft_markdown(result)
        with args.draft_pr.open("x", encoding="utf-8") as draft:
            draft.write(text)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "VERIFIED" else 2


def main():
    from . import pr_cli

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="Run a known case via the CLI using its bundled expectation")
    demo.add_argument("--case", choices=CASES, default="nova")
    demo.add_argument("--json", action="store_true", help="Print the full evidence, including real MCP calls")
    serve = commands.add_parser("serve", help="Start the browser console on 127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--state-dir", type=Path, help="Private directory for durable local trial receipts")
    serve.add_argument("--operators-file", type=Path, help="Private credential file for authenticated operators")
    serve.add_argument("--team-config", type=Path, help="Opt in to a private team GitHub Issues and review console")
    pr_cli.add_runtime_options(serve)
    serve.add_argument("--model-port", type=int, help="Opt in to a loopback-only local model runtime")
    serve.add_argument("--model", help="Model alias served by the explicitly configured local runtime")
    serve.add_argument("--patch-lab", action="store_true", help="Enable the isolated Nova workspace Patch Lab")
    serve.add_argument("--patch-model-port", type=int, help="Loopback inference port for Patch Lab generation")
    serve.add_argument("--patch-model", help="Exact local model alias for Patch Lab generation")
    serve.add_argument("--issue-connect", action="store_true", help="Enable anonymous public GitHub issue intake")
    serve.add_argument("--issue-datasette-git-dir", type=Path, help="Staged trusted Git objects for reviewed Datasette #1681")
    serve.add_argument("--issue-datasette-python", type=Path, help="Reviewed Datasette #1681 venv's bin/python")
    serve.add_argument("--self-host", action="store_true", help="Enable the bounded self-host console on a separate loopback port")
    serve.add_argument("--self-host-github", choices=("anonymous", "gh", "app"), help="Operator-selected GitHub read mode (default anonymous)")
    serve.add_argument("--self-host-app-repo", action="append", default=[], metavar="OWNER/REPO", help="Allowed GitHub App repository, repeatable")
    serve.add_argument("--self-host-app-installation", nargs=4, metavar=("INSTALLATION_ID", "CLIENT_ID", "REPO_ID", "PEM"),
                       help="Refresh a read-only GitHub App installation token for one enrolled repository")
    serve.add_argument("--self-host-datasette-git-dir", type=Path, help="Trusted staged bare Git repository for Datasette")
    serve.add_argument("--self-host-datasette-python", type=Path, help="Staged reviewed Datasette venv's bin/python")
    serve.add_argument("--self-host-qa-replica", nargs=2, metavar=("BASELINE_COMMIT", "CANDIDATE_COMMIT"),
                       help="Opt in to the reviewed private Datasette QA replica with two exact commit pins")
    serve.add_argument("--self-host-reproduction-config", type=Path, metavar="JSON",
                       help="Opt in to one staged public Python functional issue; see docs/repo-reproduction.md")
    serve.add_argument("--self-host-snapshot", action="append", nargs=3, default=[], metavar=("ID", "GIT_DIR", "COMMIT"),
                       help="Enroll an exact commit from an operator-selected bare Git folder; repeatable")
    serve.add_argument("--self-host-folder", action="append", nargs=2, default=[], metavar=("ID", "PATH"),
                       help="Enroll a local working folder to compare with the reviewed Datasette tree; repeatable")
    operators = commands.add_parser("operators", help="Create operator credentials for the loopback console")
    operators.add_argument("--file", type=Path, required=True, help="New private operator file")
    operators.add_argument("names", nargs="+", help="Distinct lowercase operator names")
    burn = commands.add_parser("burn-in", help="Repeat the real MCP trials across incident fixtures")
    burn.add_argument("--runs", type=int, default=20, choices=range(1, 51), metavar="1..50")
    candidate = commands.add_parser("candidate", help="Review and verify a trusted local sample commit")
    actions = candidate.add_subparsers(dest="action", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", type=Path, required=True, help="Root of the two-file sample Git repository")
    common.add_argument("--base", required=True, help="Full original commit ID")
    common.add_argument("--candidate", required=True, help="Full reviewed fix commit ID")
    common.add_argument("--case", choices=CASES, default="nova")
    actions.add_parser("review", parents=[common], help="Print the exact diff and expected outcome without executing code")
    verify = actions.add_parser("verify", parents=[common], help="Replay after reviewing the diff and expected outcome")
    verify.add_argument("--reviewed-sha256", required=True, help="Copy from candidate review after reviewing the diff")
    verify.add_argument("--draft-pr", type=Path, help="Create a local Markdown file only upon verification")
    pr_cli.add_parser(commands, argparse)
    receipt = commands.add_parser("verify-receipt", help="Recompute a saved team receipt locally; no replay or network")
    receipt.add_argument("receipt", type=Path, help="An unmodified downloaded JSON receipt")
    receipt.add_argument("--sha256", required=True, help="Independently recorded SHA-256 of the exact download bytes")
    receipt.add_argument("--format", choices=("json", "markdown"), default="json", help="Markdown omits private fields")
    patch_receipt = commands.add_parser("verify-patch-lab", help="Recompute a saved Nova Patch Lab verdict without replay")
    patch_receipt.add_argument("receipt", type=Path)
    patch_receipt.add_argument("--sha256", required=True, help="Recorded exact receipt byte digest")
    replica_receipt = commands.add_parser("verify-self-host-replica", help="Check a private QA replica receipt offline")
    replica_receipt.add_argument("receipt", type=Path)
    replica_receipt.add_argument("--sha256", required=True, help="Independently recorded SHA-256 of the download")
    replica_receipt.add_argument("--baseline-commit", required=True, help="Independently enrolled private baseline commit")
    replica_receipt.add_argument("--candidate-commit", required=True, help="Independently enrolled private candidate commit")
    args = parser.parse_args()
    if args.command == "verify-self-host-replica":
        from .self_host_api import MAX_RECEIPT
        from .self_host_replica import QAReplica
        from .self_host_replica_receipt import verify_replica_receipt

        try:
            replica = QAReplica(args.baseline_commit, args.candidate_commit)
            with os.fdopen(os.open(args.receipt, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                    raise ValueError("Expected a regular receipt file")
                raw = file.read(MAX_RECEIPT + 1)
            result = verify_replica_receipt(raw, args.sha256, replica)
        except (OSError, ValueError, RecursionError):
            parser.exit(1, "Private QA replica receipt rejected: invalid bytes or provenance.\n")
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["status"] == "VERIFIED" else 2
    if args.command == "verify-patch-lab":
        from .patch_lab import verify_evidence
        from .patch_lab_provider import strict_json

        try:
            with args.receipt.open("rb") as f:
                raw = f.read(131_073)
            if len(raw) > 131_072 or sha256(raw).hexdigest() != args.sha256:
                raise ValueError("Patch Lab receipt size or SHA-256 mismatch")
            saved = strict_json(raw)
            result = verify_evidence(saved)
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError) as exc:
            parser.error(f"Patch Lab evidence rejected: {exc}")
        print(json.dumps({"status": result, "receipt_sha256": args.sha256,
                          "handler_sha256": saved["review"]["handler_sha256"]}, sort_keys=True))
        return 0
    if args.command == "review-pr":
        try:
            return pr_cli.command(args)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    if args.command == "verify-receipt":
        from .offline_receipt import ReceiptCheckError, read_receipt, verify_receipt

        try:
            checked = verify_receipt(read_receipt(args.receipt), args.sha256)
        except ReceiptCheckError as exc:
            parser.error(str(exc))
        if args.format == "markdown":
            print(checked.markdown, end="")
        else:
            print(json.dumps(checked.report(), indent=2, sort_keys=True))
        return 0
    if args.command == "operators":
        from .operators import create_operator_file
        try:
            credentials = create_operator_file(args.file, args.names)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        for name, token in credentials.items():
            print(f"{name}: {token}")
        return 0
    if args.command == "candidate":
        try:
            return candidate_command(args)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    if args.command == "serve":
        if not 1024 <= args.port <= 65535:
            parser.error("--port must be between 1024 and 65535")
        if (args.model_port is None) != (args.model is None) or args.model_port == args.port:
            parser.error("Specify --model and --model-port together, on a port separate from the console")
        if args.team_config is not None and (args.operators_file is None or args.state_dir is None or args.model is not None):
            parser.error("--team-config requires explicit --operators-file and --state-dir, without a model")
        if args.team_config is None and any(item is not None for item in
                (args.synapse_cli, args.review_vendor, args.review_inputs, args.catalog_selector)):
            parser.error("Reviewed replay options require --team-config")
        if args.patch_lab and (args.state_dir is None or args.port == 18770 or any(
                item is not None for item in (args.team_config, args.model)) or (args.operators_file is not None and not args.self_host)):
            parser.error("--patch-lab requires a separate --state-dir and port, without team or planner mode")
        if ((args.patch_model_port is None) != (args.patch_model is None) or args.patch_model_port == args.port
                or (args.patch_model is not None and not args.patch_lab)):
            parser.error("Provide --patch-model and --patch-model-port together on a separate port with --patch-lab")
        if args.issue_connect and (args.state_dir is None or args.port in (18770, 18771, 18091)
                or any(item is not None for item in (args.team_config, args.operators_file, args.model))):
            parser.error("--issue-connect requires a separate --state-dir and port, without team, operator or planner mode")
        if ((args.issue_datasette_git_dir is None) != (args.issue_datasette_python is None)
                or (args.issue_datasette_python is not None and not args.issue_connect)):
            parser.error("Provide both staged Datasette paths together with --issue-connect")
        if args.self_host and (args.state_dir is None or args.port in (18091, 18770, 18771, 18773)
                or args.issue_connect or args.team_config is not None or args.model is not None):
            parser.error("--self-host requires its own --state-dir and port, without team, issue-connect or planner mode")
        if not args.self_host and any((args.self_host_github, args.self_host_app_repo,
                                      args.self_host_datasette_git_dir, args.self_host_datasette_python, args.self_host_snapshot, args.self_host_folder,
                                      args.self_host_app_installation, args.self_host_qa_replica, args.self_host_reproduction_config)):
            parser.error("Self-host source options require --self-host")
        if (args.self_host_datasette_git_dir is None) != (args.self_host_datasette_python is None):
            parser.error("Provide both staged Datasette runtime paths together")
        if args.self_host_github in ("gh", "app") and args.operators_file is None:
            parser.error("Authenticated GitHub reads require a local --operators-file")
        if (args.self_host_app_repo or args.self_host_app_installation) and args.self_host_github != "app":
            parser.error("The GitHub App allowlist requires --self-host-github app")
        if args.self_host_qa_replica and (args.self_host_github not in ("gh", "app")
                or args.self_host_datasette_git_dir is None or args.port == 18774):
            parser.error("The private QA replica requires authenticated GitHub reads, a staged Datasette runtime, and its own port")
        import uvicorn
        from .operators import Operators
        from .planner import LocalPlanner
        from .web import create_app
        try:
            planner = None if args.model_port is None else LocalPlanner(args.model_port, args.model)
            patch_provider = None
            if args.patch_model_port is not None and args.patch_model is not None:
                from .patch_lab_provider import LocalPatchProvider

                patch_provider = LocalPatchProvider(args.patch_model_port, args.patch_model)
            issue_runtime = None
            if args.issue_datasette_git_dir is not None and args.issue_datasette_python is not None:
                from .issue_connect_replay import DatasetteRuntime

                issue_runtime = DatasetteRuntime(args.issue_datasette_git_dir, args.issue_datasette_python)
            self_host = None
            reproduction = None
            if args.self_host:
                from .issue_connect_replay import DatasetteRuntime
                from .self_host_api import SelfHostConfig
                from .self_host_github import GitHubSource
                from .rich_review import Runtime as RichRuntime
                from .self_host_profile import LocalFolder, LocalSnapshot
                from .self_host_replica import QAReplica

                mode = args.self_host_github or "anonymous"
                app_installation = None
                if args.self_host_app_installation:
                    from .team_github import GitHubIssues

                    installation_id, client_id, repository_id, pem = args.self_host_app_installation
                    if len(args.self_host_app_repo) != 1 or not installation_id.isdecimal() or not repository_id.isdecimal():
                        raise ValueError("A refreshable GitHub App needs one enrolled repository and numeric IDs")
                    app_installation = GitHubIssues(args.self_host_app_repo[0], int(repository_id), int(installation_id),
                                                   client_id, Path(pem).absolute(), read_contents=True)
                github = GitHubSource(mode, tuple(args.self_host_app_repo),
                                      os.environ.get("PATCHTRIAL_GITHUB_APP_TOKEN") if mode == "app" else None,
                                      app_installation=app_installation)
                runtime = (DatasetteRuntime(args.self_host_datasette_git_dir, args.self_host_datasette_python)
                           if args.self_host_datasette_git_dir is not None else None)
                snapshots = {}
                for ident, folder, commit in args.self_host_snapshot:
                    if ident in snapshots:
                        raise ValueError("Snapshot IDs must be unique")
                    snapshots[ident] = LocalSnapshot(Path(folder), commit)
                rich_runtime = RichRuntime.configured()
                for ident, folder in args.self_host_folder:
                    if ident in snapshots or (runtime is None and rich_runtime is None):
                        raise ValueError("Working folders require unique IDs and an enrolled runner")
                    path = Path(folder).absolute()
                    if not path.is_dir() or path.is_symlink():
                        raise ValueError("Enroll an existing working directory")
                    snapshots[ident] = LocalFolder(path, runtime.git_dir if runtime else rich_runtime.repository)
                qa_replica = QAReplica(*args.self_host_qa_replica) if args.self_host_qa_replica else None
                self_host = SelfHostConfig(github, runtime, snapshots, qa_replica=qa_replica)
                if args.self_host_reproduction_config is not None:
                    from .repo_repro import Runtime as ReproductionRuntime

                    reproduction = ReproductionRuntime.from_file(args.self_host_reproduction_config)
            operator_config = None if args.operators_file is None else Operators.load(args.operators_file)
            team = None
            if args.team_config is not None:
                from .team_api import TeamService
                from .team_config import TeamConfig
                config = TeamConfig.load(args.team_config)
                if operator_config is None or not all(operator_config.has(name) for name in config.operator_names):
                    raise ValueError("Provision each team member in the operator file before starting team mode")
                team = TeamService(config, pr_runner=pr_cli.runner_from_options(args))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        state_dir = args.state_dir or Path.home() / ".local" / "state" / "patchtrial"
        uvicorn.run(create_app(planner=planner, state_dir=state_dir, operators=operator_config, team=team,
                               patch_lab=args.patch_lab, patch_provider=patch_provider,
                               issue_connect=args.issue_connect, issue_runtime=issue_runtime, self_host=self_host,
                               reproduction=reproduction),
                    host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False)
        return 0
    if args.command == "burn-in":
        start = time.monotonic()
        case_ids = itertools.cycle(case for case in CASES if case != "control")
        for number in range(1, args.runs + 1):
            case_id = next(case_ids)
            result = run_case(case_id)
            print(f"{number}/{args.runs} {case_id}: {result['status']}", flush=True)
            if result["status"] != "VERIFIED":
                describe(result)
                return 2
        print(f"Verified {args.runs}/{args.runs} isolated trials in {time.monotonic() - start:.1f}s.")
        return 0
    result = run_case(args.case)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        describe(result)
    return 0 if result["status"] == "VERIFIED" else 2


if __name__ == "__main__":
    sys.exit(main())
