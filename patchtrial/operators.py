"""Private operator credentials for the loopback console."""

from base64 import b64decode
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
from tempfile import NamedTemporaryFile


SCHEMA = "patchtrial-operators/v1"
OPERATOR = re.compile(r"[a-z][a-z0-9_.-]{0,39}\Z")
TOKEN = re.compile(r"[a-f0-9]{64}\Z")
MAX_OPERATORS = 64
MAX_FILE_BYTES = 16 * 1024


def operator_name(value):
    return isinstance(value, str) and OPERATOR.fullmatch(value) is not None


def parse_json_map(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate operator file entry")
    return obj


class Operators:
    def __init__(self, digests):
        self._digests = digests

    def has(self, name: str) -> bool:
        return name in self._digests

    @classmethod
    def load(cls, path: Path):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("Use an owned operator file with mode 0600")
            raw = source.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise ValueError("Operator file exceeds the size limit")
        try:
            parsed = json.loads(raw, object_pairs_hook=parse_json_map)
        except RecursionError as exc:
            raise ValueError("Operator file is too deeply nested") from exc
        if not isinstance(parsed, dict) or set(parsed) != {"schema", "operators"} or parsed["schema"] != SCHEMA:
            raise ValueError("Invalid operator file")
        digests = parsed["operators"]
        if not isinstance(digests, dict) or not 1 <= len(digests) <= MAX_OPERATORS or any(
            not operator_name(name) or not isinstance(value, str) or not TOKEN.fullmatch(value)
            for name, value in digests.items()
        ):
            raise ValueError("Invalid names or credential digests in operator file")
        return cls({name: bytes.fromhex(value) for name, value in digests.items()})

    def authenticate(self, header):
        if not header or len(header) > 256:
            return None
        scheme, _, payload = header.partition(" ")
        if scheme.lower() != "basic":
            return None
        try:
            names_and_tokens = b64decode(payload, validate=True).decode("ascii")
        except ValueError:
            return None
        name, _, token = names_and_tokens.partition(":")
        return self.authenticate_credentials(name, token)

    def authenticate_credentials(self, name, token):
        if not operator_name(name) or not isinstance(token, str) or not TOKEN.fullmatch(token):
            return None
        expected = self._digests.get(name, bytes(32))
        authorized = compare_digest(sha256(token.encode("ascii")).digest(), expected)
        return name if authorized and name in self._digests else None


def create_operator_file(path: Path, names):
    if not 1 <= len(names) <= MAX_OPERATORS or len(set(names)) != len(names) or not all(map(operator_name, names)):
        raise ValueError("Choose distinct lowercase operator names of 1 to 40 characters")
    credentials = {name: token_hex(32) for name in names}
    data = {"schema": SCHEMA, "operators": {
        name: sha256(token.encode("ascii")).hexdigest() for name, token in credentials.items()
    }}
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", dir=path.parent, prefix=".patchtrial-operators-", delete=False,
                                encoding="utf-8") as temp:
            temp_path = Path(temp.name)
            json.dump(data, temp, indent=2)
            temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
        os.link(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink()
    return credentials
