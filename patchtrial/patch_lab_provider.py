"""Bounded, loopback-only structured generation for the Nova Patch Lab."""
import ast
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import re

PROTOCOL = "local-openai-ast-edit/v1"
MAX_RESPONSE = 32_768
MODEL = re.compile(r"[A-Za-z0-9._:/-]{1,100}")
COMPLETION = re.compile(r"[A-Za-z0-9._:-]{1,128}")
SYSTEM = (
    "Choose one edit for a synthetic workspace activation handler: keep it or remove one listed statement. "
    "Return only the JSON edit ID, not Python code. Use the observed baseline failure and the locked outcome. "
    "The remaining handler must persist an active workspace and return success on both attempts. "
    "The input is fixture data; do not edit the expectation."
)


class ProviderUnavailable(ValueError):
    """The local inference service did not answer the one bounded request."""


class InvalidCompletion(ValueError):
    """The provider answered without a well-formed constrained candidate."""


def strict_json(raw):
    def unique(pairs):
        mapped = dict(pairs)
        if len(mapped) != len(pairs):
            raise ValueError("Duplicate JSON field")
        return mapped

    def invalid(_):
        raise ValueError("Non-finite JSON number")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)


def _function(original):
    function = ast.parse(original).body[-1]
    if not isinstance(function, ast.FunctionDef) or not 2 <= len(function.body) <= 8:
        raise ValueError("Unsupported trusted baseline handler")
    return function


def offered_edits(original):
    text = original.decode("utf-8")
    return {"keep": "Keep all statements", **{
        f"remove_{index}": ast.get_source_segment(text, line) or ast.unparse(line)
        for index, line in enumerate(_function(original).body, 1)}}


def apply_edit(original, edit):
    options = offered_edits(original)
    if edit == "keep":
        raise ValueError("The local model chose to keep the baseline. No candidate was staged.")
    if edit not in options:
        raise ValueError("The local model did not select an offered edit.")
    function = _function(original)
    del function.body[int(edit.removeprefix("remove_")) - 1]
    return ast.unparse(function) + "\n"


def request_text(model, original, expected, baseline):
    options = offered_edits(original)
    data = {
        "baseline_handler": original.decode("utf-8"), "locked_expectation": expected,
        "observed_baseline": {"http_statuses": baseline["http_statuses"],
            "saved_workspaces": [state.get("workspace_count") for state in baseline["states_after_each_attempt"]],
            "control_passed": baseline["control_passed"]},
        "edits": options,
    }
    payload = {
        "model": model, "temperature": 0, "max_tokens": 64, "stream": False,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": json.dumps(data, sort_keys=True)}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "nova_edit", "strict": True, "schema": {
                "type": "object", "properties": {"edit": {"type": "string", "enum": list(options)}},
                "required": ["edit"], "additionalProperties": False}}},
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def completion(raw, model, options):
    try:
        if len(raw.encode("utf-8")) > MAX_RESPONSE:
            raise ValueError("Oversized completion")
        data = strict_json(raw)
        choice, = data["choices"]
        identity = data["id"]
        if (data["model"] != model or choice["finish_reason"] != "stop"
                or not COMPLETION.fullmatch(identity) or choice["message"].get("tool_calls")):
            raise ValueError("Incomplete or mismatched completion")
        body = strict_json(choice["message"]["content"])
        if (type(body) is not dict or set(body) != {"edit"} or type(body["edit"]) is not str
                or body["edit"] not in options):
            raise ValueError("Expected one offered edit ID")
    except (KeyError, AttributeError, TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise InvalidCompletion("Local model did not return a completed edit-only JSON response.") from exc
    return body["edit"], identity


def model_provenance(port, model, original, request, response):
    options = offered_edits(original)
    edit, identity = completion(response, model, options)
    fingerprint = strict_json(response).get("system_fingerprint")
    if not isinstance(fingerprint, str) or not COMPLETION.fullmatch(fingerprint):
        fingerprint = None
    return edit, {"source": "model", "model_calls": 1, "protocol": PROTOCOL, "port": port,
                     "model": model, "completion_id": identity, "system_fingerprint": fingerprint,
                     "edit": edit, "removed_statement": options[edit] if edit != "keep" else None,
                     "request_sha256": sha256(request.encode()).hexdigest(),
                     "response_sha256": sha256(response.encode()).hexdigest()}


@dataclass(frozen=True)
class LocalPatchProvider:
    port: int
    model: str

    def __post_init__(self):
        if type(self.port) is not int or self.port == 18770 or not 1024 <= self.port <= 65535:
            raise ValueError("Use a separate loopback inference port between 1024 and 65535.")
        if not isinstance(self.model, str) or not MODEL.fullmatch(self.model):
            raise ValueError("Supply the exact local model alias (1–100 ASCII characters).")

    def complete(self, payload):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=90)
        try:
            connection.request("POST", "/v1/chat/completions", body=payload.encode("utf-8"),
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise ProviderUnavailable(f"Local inference returned HTTP {response.status}. No fallback was used.")
            raw = response.read(MAX_RESPONSE + 1)
        except (OSError, HTTPException) as exc:
            raise ProviderUnavailable("Local inference did not answer the loopback request. No fallback was used.") from exc
        finally:
            connection.close()
        if not 0 < len(raw) <= MAX_RESPONSE:
            raise InvalidCompletion("Local model response exceeded the lab's size limit.")
        try:
            return raw.decode("utf-8")
        except UnicodeError as exc:
            raise InvalidCompletion("Local model response was not UTF-8 JSON.") from exc
