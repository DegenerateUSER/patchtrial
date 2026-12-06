"""Local CLI proposal, explicit approval, and receipt for the shared PR runner."""
import asyncio
from hashlib import sha256
from pathlib import Path
from tempfile import gettempdir
from uuid import uuid4

from .benchmark_verdict import loads_evidence_json
from .fixtures import digest
from .pr_review import CLI_CASES, LINUX_IMAGE, PRReviewRunner, receipt_format, review_digest, validate_review
from .run_store import receipt_text, utc_now


CLI_SOURCE = "local-pinned-pr"
CLI_OPERATOR = "local-reviewer"


def add_runtime_options(parser, *, required=False, heldout=False):
    mode = parser.add_mutually_exclusive_group(required=required)
    mode.add_argument("--synapse-cli", type=Path, help="Pinned macOS Synapse CLI 0.1.9 entrypoint")
    mode.add_argument("--review-vendor", type=Path, help="Pinned Linux ARM64 Synapse vendor directory")
    parser.add_argument("--review-inputs", type=Path, required=required, help="Local directory of reviewed source archives")
    parser.add_argument("--catalog-selector", type=Path, help="Owner-only selection of pinned Linux catalog revisions")
    if heldout:
        parser.add_argument("--heldout-catalog-selector", type=Path, help="Owner-only #512 macOS A/B catalog selector")


def runner_from_options(args):
    configured = args.synapse_cli is not None or args.review_vendor is not None
    if configured != (args.review_inputs is not None):
        raise ValueError("Use --review-inputs with exactly one review runtime")
    if args.catalog_selector is not None and args.review_vendor is None:
        raise ValueError("--catalog-selector requires the pinned Linux review runtime")
    heldout = getattr(args, "heldout_catalog_selector", None)
    if heldout is not None and args.synapse_cli is None:
        raise ValueError("--heldout-catalog-selector requires the macOS Synapse CLI")
    if not configured:
        return None
    worker = None
    if args.review_vendor is not None:
        from .pr_linux_worker import LinuxWorker

        worker = LinuxWorker(LINUX_IMAGE)
    return PRReviewRunner(cli=args.synapse_cli, inputs=args.review_inputs, scratch=Path(gettempdir()).resolve(),
                          worker=worker, vendor=args.review_vendor, selector=args.catalog_selector,
                          heldout_selector=heldout)


def add_parser(commands, argparse):
    review_pr = commands.add_parser("review-pr", help="Review and run a pinned functional PR with live Synapse discovery")
    actions = review_pr.add_subparsers(dest="action", required=True)
    common = argparse.ArgumentParser(add_help=False)
    add_runtime_options(common, required=True, heldout=True)
    review = actions.add_parser("review", parents=[common], help="Print the proposal and authentic MCP catalog")
    review.add_argument("--case", choices=sorted(CLI_CASES), required=True)
    review.add_argument("--candidate", choices=("fix", "noop"), default="fix")
    run = actions.add_parser("run", parents=[common], help="Approve the saved reviewed digest and replay")
    run.add_argument("--proposal", type=Path, required=True)
    run.add_argument("--reviewed-sha256", required=True)
    run.add_argument("--receipt", type=Path, required=True, help="New local receipt path")


def command(args):
    from .offline_receipt import read_receipt

    runner = runner_from_options(args)
    if runner is None:
        raise ValueError("Choose an explicit review runtime")
    if args.action == "review":
        review = asyncio.run(runner.review(args.case, args.candidate))
        print(receipt_text({"review": review, "review_sha256": review_digest(review)}), end="")
        return 0
    if args.receipt.exists() or args.receipt.is_symlink():
        raise ValueError("Receipt path already exists; choose a new file")
    saved = loads_evidence_json(read_receipt(args.proposal))
    if type(saved) is not dict or saved.keys() != {"review", "review_sha256"}:
        raise ValueError("Expected the unchanged review-pr proposal")
    review = saved["review"]
    validate_review(review)
    checked = review_digest(review)
    if checked != saved["review_sha256"] or checked != args.reviewed_sha256:
        raise ValueError("Approval does not match the saved reviewed digest")
    case, run_id, approved_at = review["case_id"], uuid4().hex, utc_now()
    approval = {"kind": "local-cli", "operator": CLI_OPERATOR, "approval_id": uuid4().hex,
                "proposal_id": uuid4().hex, "proposal_sha256": checked, "approved_at": approved_at}
    approval["approval_sha256"] = digest(approval)
    verdict = asyncio.run(runner.run(review, checked))
    schema, scope = receipt_format(review)
    receipt = {"schema": schema, "scope": scope, "run_id": run_id, "case": {"id": case},
               "source": {"kind": CLI_SOURCE, "case_id": case}, "review": review, "approval": approval,
               "status": verdict["status"], "result": {**verdict, "run_id": run_id}, "reason": None,
               "started_at": approved_at, "finished_at": utc_now()}
    raw = receipt_text(receipt).encode("utf-8")
    with args.receipt.open("xb") as stream:
        stream.write(raw)
    print(receipt_text({"run_id": run_id, "status": verdict["status"], "reason": verdict["reason"],
                        "receipt_sha256": sha256(raw).hexdigest()}), end="")
    return 0 if verdict["status"] == "VERIFIED" else 2
