"""Strict request and response contracts for the Picho deployment API."""
from __future__ import annotations

import re
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, field_validator

_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?$")
_COMMIT = re.compile(r"^(?:[0-9a-fA-F]{7,40})?$")


class DeploymentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=48)
    repository_url: str = Field(min_length=12, max_length=512)
    branch: str = Field(default="main", min_length=1, max_length=128)
    runtime: str
    plan: str = "shared"
    commit_sha: str | None = Field(default=None, max_length=40)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not _NAME.fullmatch(value):
            raise ValueError("name must be lowercase alphanumeric with internal hyphens")
        return value

    @field_validator("repository_url")
    @classmethod
    def validate_repository_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in {"github.com", "www.github.com", "gitlab.com"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or len([part for part in parsed.path.split("/") if part]) < 2
        ):
            raise ValueError("repository_url must be a public HTTPS GitHub or GitLab repository URL")
        return value.rstrip("/")

    @field_validator("branch")
    @classmethod
    def validate_branch(cls, value: str) -> str:
        if not _BRANCH.fullmatch(value) or ".." in value or value.endswith(("/", ".")):
            raise ValueError("invalid branch name")
        return value

    @field_validator("runtime")
    @classmethod
    def validate_runtime(cls, value: str) -> str:
        if value not in {"static", "python", "node"}:
            raise ValueError("runtime must be static, python, or node")
        return value

    @field_validator("plan")
    @classmethod
    def validate_plan(cls, value: str) -> str:
        if value not in {"shared", "dedicated"}:
            raise ValueError("plan must be shared or dedicated")
        return value

    @field_validator("commit_sha")
    @classmethod
    def validate_commit_sha(cls, value: str | None) -> str | None:
        if value is not None and not _COMMIT.fullmatch(value):
            raise ValueError("commit_sha must be a 7-40 character hexadecimal SHA")
        return value.lower() if value else value
