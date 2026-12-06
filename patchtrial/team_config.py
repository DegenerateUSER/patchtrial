"""Strict, local administrator configuration for one opted-in team."""
import json
import os
from pathlib import Path
import re
import stat
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import pr_issue_enrollment
from .operators import operator_name, parse_json_map


CASE_ID = "datasette-1681"
CURATED_REPOSITORY = "simonw/datasette"
CURATED_REPOSITORY_ID = 107914493
CURATED_ISSUE_NUMBER = 1681
CURATED_ISSUE_ID = 1177101697
DATASETTE_SORT_CASE = pr_issue_enrollment.CASE_ID
DATASETTE_SORT_IDENTITY = (pr_issue_enrollment.ISSUE_NUMBER, pr_issue_enrollment.GITHUB_ID, DATASETTE_SORT_CASE)
KANBOARD_CASE_ID = "kanboard-5376"
CURATED_UPSTREAM = {
    CURATED_REPOSITORY: (CURATED_REPOSITORY_ID, CURATED_ISSUE_NUMBER, CURATED_ISSUE_ID, CASE_ID),
    "kanboard/kanboard": (16238673, 5376, 1994769734, KANBOARD_CASE_ID),
}
REPOSITORY = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}\Z")
PositiveID = Annotated[int, Field(ge=1, le=2**63 - 1)]
TeamID = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]
ImageID = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]


class StrictConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class GitHubApp(StrictConfig):
    client_id: Annotated[str, Field(pattern=r"^[a-zA-Z0-9]{1,64}$")]
    installation_id: PositiveID
    private_key_file: Annotated[str, Field(min_length=2, max_length=1024, repr=False)]

    @field_validator("private_key_file")
    @classmethod
    def absolute_key_path(cls, path):
        if any(ord(char) < 32 or ord(char) == 127 for char in path) or not Path(path).is_absolute():
            raise ValueError("Use an absolute private key file path")
        return path


class ReviewedIssue(StrictConfig):
    number: PositiveID
    github_id: PositiveID
    case_id: Literal["datasette-1681", "datasette-1980", "kanboard-5376"]


class ReviewedReplay(ReviewedIssue):
    worker_image_id: ImageID | None = None


class TeamConfig(StrictConfig):
    version: Literal[1, 2]
    team_id: TeamID
    repository: str
    repository_id: PositiveID
    operator_names: tuple[str, ...]
    reviewed_issue: ReviewedIssue | None = None
    reviewed_issues: Annotated[tuple[ReviewedReplay, ...], Field(max_length=2)] = ()
    github_app: GitHubApp = Field(repr=False)
    worker_image_id: ImageID | None = None
    canonical_datasette: bool = False

    @field_validator("version", mode="before")
    @classmethod
    def exact_version(cls, value):
        if type(value) is not int or value not in (1, 2):
            raise ValueError("Unsupported team config version")
        return value

    @field_validator("repository")
    @classmethod
    def repo_slug(cls, value):
        if not REPOSITORY.fullmatch(value) or value.partition("/")[2] in {".", ".."}:
            raise ValueError("Expected an exact GitHub owner/repository slug")
        return value

    @field_validator("operator_names", mode="before")
    @classmethod
    def convert_names(cls, value):
        if (type(value) not in (list, tuple) or not 1 <= len(value) <= 64
                or not all(map(operator_name, value)) or len(set(value)) != len(value)):
            raise ValueError("Expected 1 to 64 distinct lower-case operator names")
        return tuple(value)

    @field_validator("reviewed_issues", mode="before")
    @classmethod
    def convert_issues(cls, value):
        return tuple(value) if type(value) is list else value

    @model_validator(mode="after")
    def pinned_scope(self):
        if self.version == 1 and "reviewed_issues" in self.model_fields_set:
            raise ValueError("Version 1 uses a single reviewed_issue")
        if self.version == 2 and (not self.reviewed_issues or
                                  self.model_fields_set & {"reviewed_issue", "worker_image_id"}):
            raise ValueError("Version 2 requires reviewed_issues with per-case worker pins")
        # V1 Datasette accepts the same tracking repos as the original
        # single-recipe config. Only V2 and explicit Kanboard enrollment
        # apply the additional Kanboard canonical identity restriction.
        published = CURATED_UPSTREAM if self.version == 2 or (
            self.reviewed_issue is not None and self.reviewed_issue.case_id == KANBOARD_CASE_ID
        ) else {CURATED_REPOSITORY: CURATED_UPSTREAM[CURATED_REPOSITORY]}
        upstream = published.get(self.repository.lower())
        known_repository_id = any(recipe[0] == self.repository_id for recipe in published.values())
        if (upstream is None and known_repository_id) or (upstream is not None and upstream[0] != self.repository_id):
            raise ValueError("The curated repository identity does not match")
        if self.worker_image_id is not None and self.reviewed_issue is None:
            raise ValueError("A worker image requires an explicit reviewed issue")
        issues = self.replays
        if any(len({getattr(issue, field) for issue in issues}) != len(issues)
               for field in ("number", "github_id", "case_id")):
            raise ValueError("Each reviewed replay needs a distinct issue number, GitHub ID and case")
        for issue in issues:
            identity = (issue.number, issue.github_id, issue.case_id)
            if issue.case_id == DATASETTE_SORT_CASE:
                # Preserve an explicit enrollment on the official GitHub App
                # repository, but never let a tracking ticket claim this case.
                if self.repository.lower() != CURATED_REPOSITORY or identity != DATASETTE_SORT_IDENTITY:
                    raise ValueError("The Datasette sort case requires the exact upstream issue")
                if self.canonical_datasette:
                    raise ValueError("Enroll the Datasette sort issue only once, using one issue source")
                if issue.worker_image_id is not None:
                    raise ValueError("The Datasette sort PR uses the local Synapse review runtime, not a worker image")
            elif upstream is not None and identity != upstream[1:]:
                raise ValueError("Only the reviewed upstream issue can be mapped to the case")
        return self

    @property
    def replays(self) -> tuple[ReviewedReplay, ...]:
        if self.version == 2:
            return self.reviewed_issues
        if self.reviewed_issue is None:
            return ()
        issue = self.reviewed_issue
        return (ReviewedReplay(number=issue.number, github_id=issue.github_id, case_id=issue.case_id,
                               worker_image_id=self.worker_image_id),)

    def curated(self, number: int, github_id: int):
        return any((number, github_id) == (reviewed.number, reviewed.github_id) for reviewed in self.replays)

    @classmethod
    def load(cls, path: Path):
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("Use an owned regular team configuration file (mode 0600)")
            raw = source.read(16_385)
        if len(raw) > 16_384:
            raise ValueError("Team configuration exceeds 16 KiB")
        try:
            return cls.model_validate(json.loads(raw, object_pairs_hook=parse_json_map))
        except RecursionError as exc:
            raise ValueError("Team configuration is nested too deeply") from exc
