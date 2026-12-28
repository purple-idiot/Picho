"""Tenant-scoped custom domain registration and DNS TXT ownership verification."""
from __future__ import annotations
import os
import re
import secrets
from typing import Any
from uuid import UUID, uuid4

import dns.exception
import dns.resolver
import psycopg
from psycopg.rows import dict_row

_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_domain(value: str) -> str:
    domain = value.strip().rstrip(".").encode("idna").decode("ascii").lower()
    if len(domain) > 253 or "." not in domain:
        raise ValueError("invalid_domain")
    labels = domain.split(".")
    if any(not _LABEL.fullmatch(label) for label in labels):
        raise ValueError("invalid_domain")
    return domain

