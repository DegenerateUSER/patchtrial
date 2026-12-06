"""Pure, offline verdict rules; no Synapse, Django, or network dependencies."""
from hashlib import sha256
import json
import re

CASE = "linkding-1100"
UPSTREAM = "https://github.com/sissbruecker/linkding.git"
PATCHTRIAL = ["64fd7832670a719325a18b2dff169be1dbeb73a1", "e0c8ed07e8b3b65283fcf827ccf85bf27bc7ce61"]
BUILDS = {"base": ["20e31397cc4a7d06befcab1f375998b8bdfad55c", "935757f2d96a9de4a116111b51c214bad3e043ac"],
          "landed": ["549554cc17ab395b4c73c3e9bf0fc28603fd6dc3", "07869646db588a8c59be6f45d67e0ab058e330cb"]}
REQ = "a061a9cd37a367fd22b1cbcd945a5a5fde42a6ebe19824cf096d85d5d4bc6fc5"
SCOPE = "linux-arm64-rootless-netns-synthetic-read-only"
BUNDLES = "/api/bundles/"
PROFILE = "/api/user/profile/"
ROUTES = {PROFILE: ("profile", "get_user_profile"), BUNDLES: ("list", "list_bundles")}
MODES = {"fix": ("landed", "B"), "noop": ("base", "A"), "stale": ("landed", "A")}
FILES = ("app.py", "contract.py", "fixture.json", "isolate.sh", "oracle.py", "rules.py", "runner.py", "synapse.py", "verify.py")
VERSIONS = {"django": "5.1.10", "drf": "3.15.2", "python": "3.13.5"}
CLI = "014b8c37745748d42ee1c69d9d5bf51edfe702f26b81e5e0a9942570fe00c9ba"
NODE = "840d5ee21241ce964443ace2e1dd8224c84e51379b6202e3e93cc716325df356"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")).hexdigest()


def is_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def project(routes, allowed=tuple(ROUTES)):
    require(routes.keys() == ROUTES.keys(), "Unexpected resolver evidence")
    selected = []
    for path, (action, _tool) in ROUTES.items():
        resolved = routes[path]
        if resolved is None:
            continue
        require(type(resolved) is dict and resolved.get("get") == action, f"Unexpected GET mapping: {path}")
        if path in allowed:
            selected.append(path)
    require(PROFILE in selected, "Existing authenticated profile GET is missing")
    return selected


def catalog_check(seal, selected, contract):
    require(seal.keys() == {"version", "cli_sha256", "node_sha256", "contract_sha256", "generated_sha256", "selected", "catalog", "catalog_sha256"}
            and seal["version"] == "0.1.9" and seal["cli_sha256"] == CLI and seal["node_sha256"] == NODE and seal["contract_sha256"] == contract
            and is_digest(seal["generated_sha256"]) and seal["selected"] == [f"GET {p}" for p in selected]
            and seal["catalog_sha256"] == digest({k: v for k, v in seal.items() if k != "catalog_sha256"}), "Catalog identity mismatch")
    cat = seal["catalog"]
    require(cat.keys() == {"tools"} and sorted(t["name"] for t in cat["tools"]) == sorted(ROUTES[p][1] for p in selected)
            and all(t["inputSchema"].get("type") == "object" and t["inputSchema"].get("properties") == {}
                    and not t["inputSchema"].get("required") for t in cat["tools"]), "Unexpected MCP tool catalog")


def review_check(review):
    require(review["case_id"] == CASE and review["scope"] == SCOPE and review["operation"] == {
        "method": "GET", "path": BUNDLES, "authentication": "synthetic DRF token", "arguments": {}}, "Wrong scope")
    require(review["patchtrial"] == PATCHTRIAL and review["upstream"] == UPSTREAM and review["builds"] == BUILDS
            and review["requirements_sha256"] == REQ and review["versions"] == VERSIONS, "Wrong source or runtime pins")
    require(set(review["files"]) == set(FILES) and all(map(is_digest, review["files"].values())), "Missing file hashes")
    require(MODES[review["mode"]] == (review["candidate"], review["approved_revision"]), "Wrong case variant")
    routes = review["resolved"]
    require(routes.keys() == BUILDS.keys(), "Missing review source resolution")
    a, b = project(routes["base"]), project(routes["landed"])
    require(a == [PROFILE] and b == [PROFILE, BUNDLES], "Unregistered source mapping")
    require(review["catalogs"].keys() == {"A", "B"}, "Missing approved catalogs")
    for revision, selected in (("A", a), ("B", b)):
        catalog_check(review["catalogs"][revision], selected, review["files"]["contract.py"])


def http_row(path, status):
    return {"method": "GET", "path": path, "status": status}


def check_state(app):
    state = app["oracle_before"]
    require(app["oracle_after"] == state and is_digest(app["db_before_sha256"])
            and app["db_after_sha256"] == app["db_before_sha256"], "Read changed SQLite state")
    rs = state["response"]
    orders = [row["order"] for row in rs["results"]]
    require(rs["count"] == len(orders) == 3 and orders == [10, 20, 30]
            and state["insertion_orders"] == [30, 10, 20]
            and rs["next"] is None and rs["previous"] is None, "Independent SQLite evidence is inconsistent")
    return state


def verdict(review, evidence):
    review_check(review)
    mode = review["mode"]
    a, b = (review["catalogs"][key] for key in ("A", "B"))
    guard = evidence["namespace"]
    require(guard["outer"] != guard["inner"] and guard["architecture"] == "aarch64"
            and guard["interface"] == "lo" and guard["defaults"] == [], "No private network namespace evidence")
    candidate = evidence["candidate"]
    resolved = review["resolved"][review["candidate"]]
    require(candidate["resolved"] == resolved, "Live route resolution changed")
    live = evidence["live_catalog"]
    catalog_check(live, project(resolved), review["files"]["contract.py"])
    approved = review["catalogs"][review["approved_revision"]]
    ctl = http_row(PROFILE, 200)
    before = check_state(candidate)
    if mode == "stale":
        require(approved == a and live == b and approved != live and evidence["gate"] == "STALE_SYNAPSE_CATALOG"
                and evidence["baseline"] is evidence["call"] is evidence["pinned_old"] is None
                and candidate["trace"] == [] and candidate["bundle"] is None, "A stale catalog was not blocked before dispatch")
        return {"status": "HOLD", "reason": "STALE_SYNAPSE_CATALOG", "mcp_calls": 0, "bundle_dispatches": 0}
    baseline = evidence["baseline"]
    require(baseline["resolved"] == review["resolved"]["base"] and check_state(baseline) == before
            and baseline["trace"] == [ctl, http_row(BUNDLES, 404)] and baseline["bundle"] == {"status": 404, "body": None}
            and live == approved and evidence["gate"] == "APPROVED", "Authenticated baseline or live gate does not match")
    if mode == "noop":
        require(live == a and evidence["call"] is evidence["pinned_old"] is None
                and candidate["trace"] == baseline["trace"] and candidate["bundle"] == baseline["bundle"], "Same-tree no-op evidence differs")
        return {"status": "HOLD", "reason": "SAME_TREE_ROUTE_ABSENT", "mcp_calls": 0, "bundle_dispatches": 2}
    old = evidence["pinned_old"]
    catalog_check(old["catalog"], project(resolved, project(baseline["resolved"])), review["files"]["contract.py"])
    require(old == {"catalog": a, "trace_before": [], "trace_after": [], "mcp_calls": 0, "status": "HOLD",
                    "reason": "BUNDLE_TOOL_NOT_DISCOVERED"}, "Pinned-old ablation not established")
    call = evidence["call"]
    body = before["response"]
    require(live == b and candidate["trace"] == [ctl, http_row(BUNDLES, 200)]
            and candidate["bundle"] == {"status": 200, "body": body}
            and call["tool"] == "list_bundles" and call["arguments"] == {} and call["is_error"] is False
            and call["catalog_sha256"] == b["catalog_sha256"]
            and call["bridge_trace"] == [http_row(BUNDLES, 200)] and call["returned"] == body,
            "The generated list and authenticated SQLite result do not match")
    return {"status": "VERIFIED", "reason": "ORDERED_BUNDLE_LIST_MATCHES_SQLITE", "mcp_calls": 1, "bundle_dispatches": 2}
