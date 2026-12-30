#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""Opt-in Claude-Mem persistent cross-session memory adapter for LightAgent.

Implements ``MemoryProtocol`` (``store`` / ``retrieve``) plus 3-step
progressive disclosure helpers backed by the local Claude-Mem worker HTTP API
(``http://127.0.0.1:37777`` by default).

Security and privacy defaults:
- Pure Python stdlib HTTP transport (no ``.netrc`` leakage, no redirects,
  bounded response reads, zero browser ``Origin``/``Referer``/``Sec-Fetch-*``
  headers, ``User-Agent: claude-mem-lightagent/0.1.0``).
- Loopback-only worker URL validation unless ``allow_remote=True``.
- Iterative fixed-point redaction of nested and unclosed ``<private>`` tags
  plus ``Bearer``/API-key/private-key secrets across ``text``, ``title``, and
  ``metadata`` recursively before ``POST /api/memory/save``.
- Explicit per-user+project namespace isolation across the entire
  ``MemoryProtocol`` path (``project:<encoded>:user:<encoded>`` or
  ``user:<encoded>``), fail-closed record scope verification that rejects
  missing/unscoped/mismatched/conflicting attribution without deriving
  ownership from the caller, no raw ``observations`` or ``timeline`` blobs
  in ``MemoryProtocol.retrieve()`` results, write-side ownership metadata
  conflict rejection, and strict boolean opt-in for ``auto_save``.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
import socket
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence


DEFAULT_WORKER_URL = "http://127.0.0.1:37777"
USER_AGENT = "claude-mem-lightagent/0.1.0"
SUPPORTED_WORKER_VERSION = "claude-mem@17.18.1"
PINNED_STDIO_MCP = "npx -y claude-mem@17.18.1 mcp"
HOSTED_MCP_URL = "https://cmem.ai/api/mcp"
MAX_RESPONSE_BYTES = 1_048_576  # 1 MiB
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_OBSERVATION_IDS = 100
MAX_JSON_DEPTH = 64
MAX_JSON_INT_DIGITS = 4300
MAX_OBS_ID_DIGITS = 20
SEMANTIC_MIN_QUERY_CHARS = 20
MAX_PRIVATE_PASSES = 64
MAX_PRIVATE_ATTR_SCAN = 4096

_SCOPED_PROJECT_PREFIX = "project:"
_SCOPED_USER_MARKER = ":user:"
_USER_ONLY_PREFIX = "user:"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_USER_PROMPT_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s*|\*{1,2}|💬\s*)?User Prompt\s+#\d+\b",
    re.IGNORECASE,
)
_QUERY_ECHO_OPEN_RE = re.compile(
    r"^(?:\s*#{1,6}\s+)?(?:Timeline\s+for\s+query:\s*|No\s+observations\s+found\s+matching\s+|Found\s+observation\s+matching\s+)(.*)$",
    re.IGNORECASE,
)
_QUERY_ECHO_NO_MATCH_END_RE = re.compile(r'"\.\s*Try\s+a\s+different\s+search\s+query\.?$', re.IGNORECASE)
_QUERY_ECHO_NO_CTX_END_RE = re.compile(r'",\s*but\s+no\s+timeline\s+context\s+available\b', re.IGNORECASE)
_WORKER_SECTION_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s*|\*{1,2})?(?:Observations|Timeline|Relevant Past Work|Recent Observations|Search Results)\b",
    re.IGNORECASE,
)
_TIMELINE_TABLE_HEADER_RE = re.compile(
    r"^\s*\|\s*(?:ID|#)\s*\|.*\b(?:Time|Date|Title|Type|Summary|Read|Work|Tokens)\b",
    re.IGNORECASE,
)
_SEMANTIC_LIST_ID_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+#(\d{1,20})\b")
_TIMELINE_TABLE_ROW_ID_RE = re.compile(r"^\s*\|\s*#?(\d{1,20})\s*\|")
_OBSERVATION_ENTRY_ID_RE = re.compile(r"^\s*(?:[-*]\s*)?Observation\s+#(\d{1,20})\b", re.IGNORECASE)

_PRIVATE_OPEN_CANDIDATE_RE = re.compile(r"<private(?=\s|>)", re.IGNORECASE)
_PRIVATE_CLOSE_RE = re.compile(r"</private(?:\s[^<>]*)?>", re.IGNORECASE)

_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE | re.DOTALL,
)
_PRIVATE_KEY_UNCLOSED_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*\Z",
    re.IGNORECASE | re.DOTALL,
)
_BEARER_RE = re.compile(
    r"\bBearer\s+[A-Za-z0-9._~+/=-]{4,}",
    re.IGNORECASE,
)
_SECRET_PATTERNS = (
    re.compile(r"\bsk-(?:ant-|proj-|svcacct-)?[A-Za-z0-9_-]{12,}"),
    re.compile(r"\bgh[po]_[A-Za-z0-9]{12,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    re.compile(r"\bxox[bpas]-[A-Za-z0-9-]{10,}"),
)


class ClaudeMemError(ValueError):
    """Validation error raised before issuing an unsafe worker request."""


def validate_project(project: Any) -> str:
    """Fail closed when ``project`` is missing, non-string, or whitespace-only."""
    if not isinstance(project, str) or not project.strip():
        raise ClaudeMemError("project must be a non-empty string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in project):
        raise ClaudeMemError("project contains control characters")
    return project.strip()


def scoped_user_project(project: str | None, user_id: str) -> str:
    """Build an unambiguous, isolated per-user Claude-Mem project namespace.

    Percent-encodes ``project`` and ``user_id`` with ``safe=""`` so distinct
    ``(project, user_id)`` pairs can never collide on delimiter characters.
    """
    clean_user = validate_project(user_id)
    encoded_user = urllib.parse.quote(clean_user, safe="")
    if project is None:
        return f"{_USER_ONLY_PREFIX}{encoded_user}"
    clean_project = validate_project(project)
    encoded_project = urllib.parse.quote(clean_project, safe="")
    return f"{_SCOPED_PROJECT_PREFIX}{encoded_project}{_SCOPED_USER_MARKER}{encoded_user}"


def parse_scoped_user_project(scoped_project: Any) -> tuple[str | None, str] | None:
    """Parse a canonical per-user namespace back into ``(project, user_id)``.

    Returns ``None`` when ``scoped_project`` is missing, non-string, or not a
    canonical namespace produced by ``scoped_user_project``.
    """
    if not isinstance(scoped_project, str) or not scoped_project:
        return None
    try:
        if scoped_project.startswith(_SCOPED_PROJECT_PREFIX):
            rest = scoped_project[len(_SCOPED_PROJECT_PREFIX):]
            if _SCOPED_USER_MARKER not in rest:
                return None
            raw_project, raw_user = rest.split(_SCOPED_USER_MARKER, 1)
            if not raw_project or not raw_user or ":" in raw_project or ":" in raw_user:
                return None
            decoded_project = urllib.parse.unquote(raw_project)
            decoded_user = urllib.parse.unquote(raw_user)
            if scoped_user_project(decoded_project, decoded_user) != scoped_project:
                return None
            return decoded_project, decoded_user
        if scoped_project.startswith(_USER_ONLY_PREFIX):
            raw_user = scoped_project[len(_USER_ONLY_PREFIX):]
            if not raw_user or ":" in raw_user:
                return None
            decoded_user = urllib.parse.unquote(raw_user)
            if scoped_user_project(None, decoded_user) != scoped_project:
                return None
            return None, decoded_user
    except ClaudeMemError:
        return None
    return None


def _bounded_obs_id(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if value <= 0 or len(str(value)) > MAX_OBS_ID_DIGITS:
            return None
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.isdigit() and len(cleaned) <= MAX_OBS_ID_DIGITS:
            parsed = int(cleaned)
            return parsed if parsed > 0 else None
    return None


def _reject_non_finite_constant(token: str) -> Any:
    raise ClaudeMemError(f"non-finite JSON constant {token!r} is not allowed")


def _bounded_parse_int(token: str) -> int:
    digits = token.lstrip("+-")
    if len(digits) > MAX_JSON_INT_DIGITS:
        raise ClaudeMemError(f"JSON integer exceeds {MAX_JSON_INT_DIGITS} digits")
    return int(token)


def _check_json_depth(value: Any, max_depth: int = MAX_JSON_DEPTH) -> None:
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > max_depth:
            raise ClaudeMemError(f"JSON nesting depth exceeds {max_depth}")
        if isinstance(node, dict):
            for child in node.values():
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))
        elif isinstance(node, list):
            for child in node:
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))


def _is_payload_refusal(data: Any) -> bool:
    if not isinstance(data, Mapping):
        return False
    return (
        data.get("isError") is True
        or data.get("ok") is False
        or data.get("success") is False
    )


def validate_worker_url(base_url: str, *, allow_remote: bool = False) -> str:
    """Validate and normalize a Claude-Mem worker base URL (loopback by default)."""
    if type(allow_remote) is not bool:
        raise ClaudeMemError("allow_remote must be a boolean")
    if not isinstance(base_url, str) or not base_url or any(ord(ch) < 33 or ord(ch) == 127 for ch in base_url):
        raise ClaudeMemError("worker URL must be a non-empty string without whitespace")
    try:
        parsed = urllib.parse.urlsplit(base_url)
        port = parsed.port
    except ValueError as exc:
        raise ClaudeMemError("invalid worker URL") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or "%" in parsed.netloc
        or "%" in parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ClaudeMemError(
            "worker URL must be a credential-free HTTP(S) root without percent-encoded host, path, query, or fragment"
        )
    host = parsed.hostname.lower()
    is_loopback = host in _LOOPBACK_HOSTS
    if not is_loopback:
        try:
            ip_obj = ipaddress.ip_address(host)
            is_loopback = ip_obj.is_loopback or (
                isinstance(ip_obj, ipaddress.IPv6Address)
                and ip_obj.ipv4_mapped is not None
                and ip_obj.ipv4_mapped.is_loopback
            )
        except ValueError:
            is_loopback = False
    if not is_loopback:
        if not allow_remote:
            raise ClaudeMemError(
                "remote Claude-Mem worker URL refused; only loopback endpoints are permitted by default"
            )
        if parsed.scheme != "https":
            raise ClaudeMemError("remote Claude-Mem worker URLs must use https://")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urllib.parse.urlunsplit((parsed.scheme, netloc, "", "", ""))


def _validate_token(token: str | None) -> str | None:
    if token is None:
        return None
    if not isinstance(token, str):
        raise ClaudeMemError("token must be a string")
    if not token:
        return None
    if any(ord(ch) <= 32 or ord(ch) >= 127 for ch in token):
        raise ClaudeMemError("invalid_token: token must be printable ASCII without whitespace or control characters")
    return token


def _find_private_opener_end(text: str, start: int) -> tuple[int, bool]:
    n = len(text)
    pos = start + 8
    if pos >= n:
        return -1, False
    if text[pos] == ">":
        return pos + 1, False
    if not text[pos].isspace():
        return -1, False
    limit = min(n, pos + MAX_PRIVATE_ATTR_SCAN)
    quote: str | None = None
    saw_gt_in_quote = False
    j = pos + 1
    while j < limit:
        ch = text[j]
        if quote is None:
            if ch == ">":
                return j + 1, False
            if ch == "<":
                return -1, False
            if ch in ('"', "'"):
                quote = ch
        else:
            if ch == ">":
                saw_gt_in_quote = True
            elif ch == quote:
                quote = None
        j += 1
    return -1, (j >= pos + MAX_PRIVATE_ATTR_SCAN or (quote is not None and saw_gt_in_quote))


def _strip_private_tags(text: str) -> str:
    cleaned = text
    for _ in range(MAX_PRIVATE_PASSES):
        ranges: list[tuple[int, int]] = []
        stack: list[int] = []
        pos = 0
        n = len(cleaned)
        while pos < n:
            idx = cleaned.find("<", pos)
            if idx == -1:
                break
            low_slice = cleaned[idx : idx + 10].lower()
            if low_slice.startswith("</private"):
                close_m = _PRIVATE_CLOSE_RE.match(cleaned, idx)
                if close_m is not None:
                    if stack:
                        open_start = stack.pop()
                        if not stack:
                            ranges.append((open_start, close_m.end()))
                    pos = close_m.end()
                    continue
            if low_slice.startswith("<private") and _PRIVATE_OPEN_CANDIDATE_RE.match(cleaned, idx):
                end_pos, hit_cap = _find_private_opener_end(cleaned, idx)
                if hit_cap:
                    outer = stack[0] if stack else idx
                    stack.clear()
                    ranges.append((outer, n))
                    break
                if end_pos != -1:
                    stack.append(idx)
                    pos = end_pos
                    continue
            pos = idx + 1

        if stack:
            ranges.append((stack[0], n))

        if ranges:
            parts: list[str] = []
            prev = 0
            for start_i, end_i in ranges:
                if start_i > prev:
                    parts.append(cleaned[prev:start_i])
                prev = max(prev, end_i)
            if prev < n:
                parts.append(cleaned[prev:])
            cleaned = "".join(parts)
            continue

        updated, count = _PRIVATE_CLOSE_RE.subn("", cleaned, count=1)
        if count == 0:
            break
        cleaned = updated
    else:
        raise ClaudeMemError("private-tag normalization exceeded pass limit")
    return cleaned


def redact_sensitive_text(value: str) -> str:
    """Strip nested/unclosed <private> tags in linear time and scrub secrets."""
    current = _strip_private_tags(value)
    current = _PRIVATE_KEY_BLOCK_RE.sub("[REDACTED_PRIVATE_KEY]", current)
    current = _PRIVATE_KEY_UNCLOSED_RE.sub("[REDACTED_PRIVATE_KEY]", current)
    current = _BEARER_RE.sub("Bearer [REDACTED]", current)
    for pattern in _SECRET_PATTERNS:
        current = pattern.sub("[REDACTED]", current)
    return current


def redact_recursive(value: Any) -> Any:
    """Recursively redact strings inside dicts, lists, and tuples (keys and values)."""
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, Mapping):
        redacted_dict: dict[str, Any] = {}
        for key, item in value.items():
            clean_key = redact_sensitive_text(key) if isinstance(key, str) else str(key)
            redacted_dict[clean_key] = redact_recursive(item)
        return redacted_dict
    if isinstance(value, list):
        return [redact_recursive(item) for item in value]
    if isinstance(value, tuple):
        return [redact_recursive(item) for item in value]
    return value


def _mask_timeline_query_echo(text: str, query: str | None) -> str:
    """Replace an exact echoed timeline query string with empty quotes for ID parsing only."""
    if not text or not isinstance(query, str) or not query:
        return text
    masked = text
    for prefix in (
        "Timeline for query: ",
        "No observations found matching ",
        "Found observation matching ",
    ):
        needle = f'{prefix}"{query}"'
        if needle in masked:
            masked = masked.replace(needle, f'{prefix}""')
    return masked


def extract_observation_ids(text: str, *, query: str | None = None) -> list[int]:
    """Parse structural ``#<id>`` observation references while isolating User Prompt and query-echo blocks."""
    seen: set[int] = set()
    ids: list[int] = []
    in_user_prompt = False
    in_worker_table = False
    in_query_echo = False
    query_echo_quotes = 0
    parse_text = _mask_timeline_query_echo(text or "", query)
    for line in parse_text.splitlines():
        stripped = line.strip()
        if in_query_echo:
            if _TIMELINE_TABLE_HEADER_RE.match(line):
                in_query_echo = False
                in_worker_table = True
                continue
            query_echo_quotes += stripped.count('"')
            if _QUERY_ECHO_NO_MATCH_END_RE.search(stripped) or _QUERY_ECHO_NO_CTX_END_RE.search(stripped):
                in_query_echo = False
                continue
            if stripped.endswith('"') and query_echo_quotes % 2 == 0:
                in_query_echo = False
                continue
            if stripped.startswith("**Anchor:** Observation #") or stripped.startswith("**Window:** "):
                in_query_echo = False
            continue

        echo_match = _QUERY_ECHO_OPEN_RE.match(line)
        if echo_match is not None:
            rest = echo_match.group(1)
            rest_lstrip = rest.lstrip()
            rest_rstrip = rest.rstrip()
            if rest_lstrip.startswith('"'):
                quote_count = rest_rstrip.count('"')
                if (
                    _QUERY_ECHO_NO_MATCH_END_RE.search(rest_rstrip)
                    or _QUERY_ECHO_NO_CTX_END_RE.search(rest_rstrip)
                    or (rest_rstrip.endswith('"') and quote_count >= 2 and quote_count % 2 == 0)
                ):
                    continue
                in_query_echo = True
                query_echo_quotes = quote_count
                in_worker_table = False
                continue
            continue

        if _USER_PROMPT_HEADING_RE.match(line):
            in_user_prompt = True
            in_worker_table = False
            continue
        if in_user_prompt:
            if _TIMELINE_TABLE_HEADER_RE.match(line):
                in_user_prompt = False
                in_worker_table = True
                continue
            if _WORKER_SECTION_HEADING_RE.match(line):
                in_user_prompt = False
                in_worker_table = False
                continue
            if _OBSERVATION_ENTRY_ID_RE.match(line):
                in_user_prompt = False
                in_worker_table = False
            else:
                continue

        if _TIMELINE_TABLE_HEADER_RE.match(line):
            in_worker_table = True
            continue
        if in_worker_table:
            stripped = line.strip()
            if not stripped or not stripped.startswith("|"):
                in_worker_table = False
            else:
                if set(stripped.replace("|", "").replace("-", "").replace(":", "").strip()) == set():
                    continue
                row_m = _TIMELINE_TABLE_ROW_ID_RE.match(line)
                if row_m:
                    obs_id = _bounded_obs_id(row_m.group(1))
                    if obs_id is not None and obs_id not in seen:
                        seen.add(obs_id)
                        ids.append(obs_id)
                continue

        m = _SEMANTIC_LIST_ID_RE.match(line) or _OBSERVATION_ENTRY_ID_RE.match(line)
        if not m and line.lstrip().startswith("|"):
            m = _TIMELINE_TABLE_ROW_ID_RE.match(line)
        if m:
            obs_id = _bounded_obs_id(m.group(1))
            if obs_id is not None and obs_id not in seen:
                seen.add(obs_id)
                ids.append(obs_id)
    return ids


def _filter_by_project(items: Any, project: str) -> list[dict[str, Any]]:
    """Fail closed: keep only dict records carrying an exact matching ``project``."""
    if not isinstance(items, list):
        return []
    filtered: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item_project = item.get("project")
        if not isinstance(item_project, str) or item_project != project:
            continue
        filtered.append(item)
    return filtered


def _env_truthy(value: str | None) -> bool:
    return isinstance(value, str) and value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ClaudeMemConfig:
    """Explicit opt-in configuration for the Claude-Mem worker client."""

    base_url: str = DEFAULT_WORKER_URL
    token: str | None = field(default=None, repr=False)
    allow_remote: bool = False
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_response_bytes: int = MAX_RESPONSE_BYTES

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "ClaudeMemConfig":
        env = os.environ if environ is None else environ
        raw_url = (env.get("CLAUDE_MEM_URL") or DEFAULT_WORKER_URL).strip()
        raw_token = env.get("CLAUDE_MEM_API_TOKEN") or env.get("CLAUDE_MEM_TOKEN")
        allow_remote = _env_truthy(env.get("CLAUDE_MEM_ALLOW_REMOTE"))
        return cls(
            base_url=raw_url,
            token=raw_token,
            allow_remote=allow_remote,
        )


class ClaudeMemClient:
    """Stdlib HTTP client for the verified ``127.0.0.1:37777`` Claude-Mem API."""

    def __init__(
        self,
        base_url: str = DEFAULT_WORKER_URL,
        *,
        token: str | None = None,
        allow_remote: bool = False,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self.base_url = validate_worker_url(base_url, allow_remote=allow_remote)
        self.token = _validate_token(token)
        if not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise ClaudeMemError("timeout_seconds must be positive")
        if not isinstance(max_response_bytes, int) or max_response_bytes <= 0:
            raise ClaudeMemError("max_response_bytes must be a positive integer")
        self.timeout_seconds = float(timeout_seconds)
        self.max_response_bytes = max_response_bytes
        self._parsed = urllib.parse.urlsplit(self.base_url)

    def __repr__(self) -> str:
        token_state = "***" if self.token else None
        return f"ClaudeMemClient(base_url={self.base_url!r}, token={token_state!r})"

    @classmethod
    def from_config(cls, config: ClaudeMemConfig) -> "ClaudeMemClient":
        return cls(
            base_url=config.base_url,
            token=config.token,
            allow_remote=config.allow_remote,
            timeout_seconds=config.timeout_seconds,
            max_response_bytes=config.max_response_bytes,
        )

    def _headers(self, *, has_body: bool, include_auth: bool = True) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Connection": "close",
        }
        if has_body:
            headers["Content-Type"] = "application/json; charset=utf-8"
        if include_auth and self.token is not None:
            headers["X-Claude-Mem-Token"] = self.token
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request_json(
        self,
        method: str,
        path_and_query: str,
        *,
        payload: dict[str, Any] | None = None,
        include_auth: bool = True,
    ) -> tuple[bool, int | None, Any, str | None, bool]:
        host = self._parsed.hostname or "127.0.0.1"
        port = self._parsed.port
        body = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else None
        )
        headers = self._headers(has_body=body is not None, include_auth=include_auth)
        deadline = time.monotonic() + self.timeout_seconds
        conn: http.client.HTTPConnection | None = None
        try:
            if self._parsed.scheme == "https":
                conn = http.client.HTTPSConnection(
                    host, port=port, timeout=self.timeout_seconds
                )
            else:
                conn = http.client.HTTPConnection(
                    host, port=port, timeout=self.timeout_seconds
                )
            conn.request(method, path_and_query, body=body, headers=headers)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False, None, None, "request timeout exceeded", False
            if conn.sock is not None:
                conn.sock.settimeout(remaining)
            response = conn.getresponse()
            status = response.status
            if 300 <= status < 400:
                return False, status, None, "redirects are refused", True

            cl_headers = response.headers.get_all("Content-Length") or []
            expected_length: int | None = None
            if len(cl_headers) > 1:
                return False, status, None, "conflicting Content-Length headers", True
            if len(cl_headers) == 1:
                raw_cl = cl_headers[0].strip()
                if not raw_cl or not raw_cl.isascii() or not raw_cl.isdigit() or len(raw_cl) > MAX_OBS_ID_DIGITS:
                    return False, status, None, "invalid Content-Length header", True
                expected_length = int(raw_cl)
                if expected_length > self.max_response_bytes:
                    return False, status, None, "response exceeded safe byte limit", True

            chunks: list[bytes] = []
            total = 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False, status, None, "response timeout exceeded", False
                if conn.sock is not None:
                    conn.sock.settimeout(remaining)
                chunk = response.read(min(65536, self.max_response_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_response_bytes:
                    return False, status, None, "response exceeded safe byte limit", True
                chunks.append(chunk)
            if expected_length is not None and total != expected_length:
                return False, status, None, f"Content-Length mismatch ({total}/{expected_length})", True
            if status in (401, 403):
                return False, status, None, f"worker returned HTTP {status}", True
            if not (200 <= status < 300):
                return False, status, None, f"worker returned HTTP {status}", False
            raw = b"".join(chunks)
            decoded = json.loads(
                raw.decode("utf-8"),
                parse_constant=_reject_non_finite_constant,
                parse_int=_bounded_parse_int,
            )
            _check_json_depth(decoded, MAX_JSON_DEPTH)
            return True, status, decoded, None, False
        except http.client.HTTPException as exc:
            return False, None, None, f"{type(exc).__name__}: {exc}", True
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            RecursionError,
            ValueError,
        ) as exc:
            return False, None, None, f"{type(exc).__name__}: {exc}", True
        except (OSError, TimeoutError, socket.timeout) as exc:
            return False, None, None, f"{type(exc).__name__}: {exc}", False
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass

    def health(self) -> dict[str, Any]:
        """Probe ``GET /api/health`` requiring explicit positive health confirmation."""
        ok, status, data, error, _sec = self._request_json(
            "GET", "/api/health", include_auth=False
        )
        if not ok or not isinstance(data, dict) or _is_payload_refusal(data):
            return {
                "ok": False,
                "status": "offline",
                "http_status": status,
                "error": error or "invalid health payload",
            }
        status_val = str(data.get("status", "")).strip().lower()
        confirmed = data.get("ok") is True or data.get("healthy") is True or status_val in {"ok", "healthy", "ready"}
        if not confirmed:
            return {
                "ok": False,
                "status": "offline",
                "http_status": status,
                "error": "health check lacked positive confirmation",
            }
        return {
            "ok": True,
            "status": data.get("status", "ok"),
            "http_status": status,
            "data": data,
        }

    def search(
        self,
        *,
        project: str,
        query: str = "",
        obs_type: str | None = None,
        result_type: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Step 1 index discovery via ``GET /api/search?format=json``."""
        clean_project = validate_project(project)
        params: dict[str, str] = {
            "format": "json",
            "project": clean_project,
            "limit": str(max(1, min(int(limit), 100))),
        }
        if isinstance(query, str) and query.strip():
            params["query"] = query.strip()
        if isinstance(obs_type, str) and obs_type.strip():
            params["obs_type"] = obs_type.strip()
        if isinstance(result_type, str) and result_type.strip():
            params["type"] = result_type.strip()
        path = f"/api/search?{urllib.parse.urlencode(params)}"
        ok, status, data, error, sec_err = self._request_json("GET", path)
        if not ok or not isinstance(data, dict) or _is_payload_refusal(data):
            return {
                "ok": False,
                "offline": True,
                "security_error": sec_err or _is_payload_refusal(data),
                "project": clean_project,
                "query": query,
                "observations": [],
                "sessions": [],
                "prompts": [],
                "totalResults": 0,
                "http_status": status,
                "error": error or "search unavailable",
            }
        observations = _filter_by_project(data.get("observations"), clean_project)
        sessions = _filter_by_project(data.get("sessions"), clean_project)
        prompts = _filter_by_project(data.get("prompts"), clean_project)
        return {
            "ok": True,
            "offline": False,
            "project": clean_project,
            "query": data.get("query", query),
            "observations": observations,
            "sessions": sessions,
            "prompts": prompts,
            "totalResults": len(observations) + len(sessions) + len(prompts),
        }

    def semantic_context(
        self,
        *,
        query: str,
        project: str,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Step 1b semantic fallback via ``POST /api/context/semantic`` (strictly >= 20 chars)."""
        clean_project = validate_project(project)
        clean_query = query.strip() if isinstance(query, str) else ""
        if len(clean_query) < SEMANTIC_MIN_QUERY_CHARS:
            return {
                "ok": True,
                "skipped": True,
                "reason": "query_too_short",
                "project": clean_project,
                "context": "",
                "observation_ids": [],
                "count": 0,
            }
        ok, status, data, error, sec_err = self._request_json(
            "POST",
            "/api/context/semantic",
            payload={
                "q": clean_query,
                "project": clean_project,
                "limit": max(1, min(int(limit), 100)),
                "format": "index",
            },
        )
        if not ok or not isinstance(data, dict) or _is_payload_refusal(data):
            return {
                "ok": False,
                "offline": True,
                "security_error": sec_err or _is_payload_refusal(data),
                "project": clean_project,
                "context": "",
                "observation_ids": [],
                "count": 0,
                "http_status": status,
                "error": error or "semantic context unavailable",
            }
        context_text = data.get("context")
        if not isinstance(context_text, str):
            context_text = ""
        obs_ids = extract_observation_ids(context_text)
        return {
            "ok": True,
            "offline": False,
            "project": clean_project,
            "context": context_text,
            "observation_ids": obs_ids,
            "count": data.get("count", len(obs_ids)),
        }

    def timeline(
        self,
        *,
        project: str,
        anchor: int | None = None,
        query: str | None = None,
        depth_before: int = 3,
        depth_after: int = 3,
    ) -> dict[str, Any]:
        """Step 2 chronological context via ``GET /api/timeline`` (``anchor`` XOR ``query``)."""
        clean_project = validate_project(project)
        has_anchor = anchor is not None
        clean_query = query.strip() if isinstance(query, str) and query.strip() else None
        has_query = clean_query is not None
        if has_anchor == has_query:
            raise ClaudeMemError(
                "timeline requires exactly one of anchor or query (mutually exclusive)"
            )
        params: dict[str, str] = {
            "project": clean_project,
            "depth_before": str(max(0, min(int(depth_before), 50))),
            "depth_after": str(max(0, min(int(depth_after), 50))),
        }
        if has_anchor:
            if _bounded_obs_id(anchor) is None:
                raise ClaudeMemError("anchor must be a positive integer (<= 20 digits)")
            params["anchor"] = str(anchor)
        else:
            assert clean_query is not None
            params["query"] = clean_query
        path = f"/api/timeline?{urllib.parse.urlencode(params)}"
        ok, status, data, error, _sec = self._request_json("GET", path)
        if not ok or not isinstance(data, dict):
            return {
                "ok": False,
                "offline": True,
                "project": clean_project,
                "text": "",
                "observation_ids": [],
                "http_status": status,
                "error": error or "timeline unavailable",
            }
        content = data.get("content")
        text_parts: list[str] = []
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    text_parts.append(block["text"])
        timeline_text = "\n".join(text_parts)
        if _is_payload_refusal(data):
            return {
                "ok": False,
                "offline": False,
                "project": clean_project,
                "text": timeline_text,
                "observation_ids": [],
                "error": timeline_text or "timeline returned an error",
            }
        return {
            "ok": True,
            "offline": False,
            "project": clean_project,
            "text": timeline_text,
            "observation_ids": extract_observation_ids(timeline_text, query=clean_query),
        }

    def observations_batch(
        self,
        *,
        ids: Sequence[int],
        project: str,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Step 3 full observation fetch via ``POST /api/observations/batch``."""
        clean_project = validate_project(project)
        clean_ids: list[int] = []
        for item in ids:
            bounded = _bounded_obs_id(item)
            if bounded is None or isinstance(item, str):
                raise ClaudeMemError("observation ids must be positive integers (<= 20 digits)")
            if bounded not in clean_ids:
                clean_ids.append(bounded)
            if len(clean_ids) >= MAX_OBSERVATION_IDS:
                break
        if not clean_ids:
            return {
                "ok": True,
                "offline": False,
                "project": clean_project,
                "observations": [],
            }
        ok, status, data, error, _sec = self._request_json(
            "POST",
            "/api/observations/batch",
            payload={
                "ids": clean_ids,
                "project": clean_project,
                "countAccess": False,
                "limit": max(1, min(int(limit), MAX_OBSERVATION_IDS)),
            },
        )
        if not ok or _is_payload_refusal(data):
            return {
                "ok": False,
                "offline": True,
                "project": clean_project,
                "observations": [],
                "http_status": status,
                "error": error or "observations batch unavailable",
            }
        if isinstance(data, list):
            raw_observations = data
        elif isinstance(data, dict):
            raw_observations = data.get("observations", [])
        else:
            raw_observations = []
        expected = set(clean_ids)
        observations = [
            item
            for item in _filter_by_project(raw_observations, clean_project)
            if _bounded_obs_id(item.get("id")) in expected
        ]
        return {
            "ok": True,
            "offline": False,
            "project": clean_project,
            "observations": observations,
        }

    def progressive_recall(
        self,
        *,
        query: str,
        project: str,
        limit: int = 5,
        depth_before: int = 2,
        depth_after: int = 2,
        include_timeline: bool = True,
    ) -> dict[str, Any]:
        """Execute 3-step progressive disclosure recall (search -> timeline -> batch)."""
        clean_project = validate_project(project)
        clean_query = query.strip() if isinstance(query, str) else ""
        step1 = self.search(project=clean_project, query=clean_query, limit=limit)
        if step1.get("security_error"):
            return {
                "ok": False,
                "offline": True,
                "project": clean_project,
                "query": clean_query,
                "index": step1,
                "semantic": None,
                "timeline": None,
                "observations": [],
            }
        candidate_ids: list[int] = []
        for obs in step1.get("observations", []):
            obs_id = _bounded_obs_id(obs.get("id"))
            if obs_id is not None and obs_id not in candidate_ids:
                candidate_ids.append(obs_id)

        semantic_result: dict[str, Any] | None = None
        if not candidate_ids and len(clean_query) >= SEMANTIC_MIN_QUERY_CHARS:
            semantic_result = self.semantic_context(
                query=clean_query, project=clean_project, limit=limit
            )
            if semantic_result.get("security_error"):
                return {
                    "ok": False,
                    "offline": True,
                    "project": clean_project,
                    "query": clean_query,
                    "index": step1,
                    "semantic": semantic_result,
                    "timeline": None,
                    "observations": [],
                }
            for obs_id in semantic_result.get("observation_ids", []):
                bounded = _bounded_obs_id(obs_id)
                if bounded is not None and bounded not in candidate_ids:
                    candidate_ids.append(bounded)

        timeline_result: dict[str, Any] | None = None
        if include_timeline and candidate_ids:
            timeline_result = self.timeline(
                project=clean_project,
                anchor=candidate_ids[0],
                depth_before=depth_before,
                depth_after=depth_after,
            )

        batch_ids = candidate_ids[: max(1, min(int(limit), MAX_OBSERVATION_IDS))]
        batch_result = (
            self.observations_batch(ids=batch_ids, project=clean_project, limit=limit)
            if batch_ids
            else {
                "ok": step1.get("ok", False),
                "offline": step1.get("offline", False),
                "observations": [],
            }
        )
        return {
            "ok": bool(step1.get("ok") or (semantic_result and semantic_result.get("ok"))),
            "offline": bool(step1.get("offline"))
            and (semantic_result is None or bool(semantic_result.get("offline"))),
            "project": clean_project,
            "query": clean_query,
            "index": step1,
            "semantic": semantic_result,
            "timeline": timeline_result,
            "observations": batch_result.get("observations", []),
        }

    def save_memory(
        self,
        *,
        text: str,
        project: str,
        title: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        cwd: str | None = None,
    ) -> dict[str, Any]:
        """Explicitly save a durable memory via ``POST /api/memory/save`` after redaction."""
        clean_project = validate_project(project)
        if not isinstance(text, str):
            raise ClaudeMemError("text must be a string")
        redacted_text = redact_sensitive_text(text).strip()
        if not redacted_text:
            return {
                "ok": True,
                "saved": False,
                "skipped": True,
                "reason": "empty_after_redaction",
                "project": clean_project,
            }
        payload: dict[str, Any] = {
            "text": redacted_text,
            "project": clean_project,
        }
        if title is not None:
            if not isinstance(title, str):
                raise ClaudeMemError("title must be a string")
            redacted_title = redact_sensitive_text(title).strip()
            if redacted_title:
                payload["title"] = redacted_title
        if metadata is not None:
            if not isinstance(metadata, Mapping):
                raise ClaudeMemError("metadata must be a mapping")
            payload["metadata"] = redact_recursive(dict(metadata))
        if cwd is not None:
            if not isinstance(cwd, str) or not cwd.strip():
                raise ClaudeMemError("cwd must be a non-empty string when provided")
            payload["cwd"] = cwd.strip()
        ok, status, data, error, _sec = self._request_json(
            "POST", "/api/memory/save", payload=payload
        )
        if not ok:
            return {
                "ok": False,
                "saved": False,
                "offline": True,
                "project": clean_project,
                "http_status": status,
                "error": error or "memory save unavailable",
            }
        if isinstance(data, Mapping) and (_is_payload_refusal(data) or data.get("saved") is False):
            return {
                "ok": False,
                "saved": False,
                "offline": False,
                "project": clean_project,
                "response": data,
            }
        return {
            "ok": True,
            "saved": True,
            "offline": False,
            "project": clean_project,
            "response": data,
        }


def _observation_to_text(obs: Mapping[str, Any]) -> str:
    for key in ("text", "narrative", "content", "summary", "subtitle", "title"):
        value = obs.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _verify_record_scope(
    obs: Mapping[str, Any],
    *,
    expected_scoped_project: str,
    expected_project: str | None,
    require_explicit_user_id: bool = False,
) -> tuple[str, str | None, str, dict[str, Any]] | None:
    """Verify a returned worker observation carries unambiguous, non-conflicting scope.

    Returns ``(verified_user_id, verified_project, verified_scoped_project, verified_metadata)``
    derived strictly from the returned record, or ``None`` if scope is missing,
    mismatched, malformed, or conflicting.
    """
    raw_scoped = obs.get("project")
    if not isinstance(raw_scoped, str) or raw_scoped != expected_scoped_project:
        return None
    parsed = parse_scoped_user_project(raw_scoped)
    if parsed is None:
        return None
    record_project, record_user_id = parsed
    if record_project != expected_project:
        return None

    raw_meta = obs.get("metadata")
    if raw_meta is not None and not isinstance(raw_meta, Mapping):
        return None
    obs_meta = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}

    explicit_users: list[str] = []
    for container in (obs, obs_meta):
        for key in ("user_id", "userId"):
            if key in container:
                val = container.get(key)
                if not isinstance(val, str) or not val.strip():
                    return None
                explicit_users.append(val.strip())
    if require_explicit_user_id and not explicit_users:
        return None
    for uid in explicit_users:
        if uid != record_user_id:
            return None

    if "scoped_project" in obs_meta:
        meta_scoped = obs_meta.get("scoped_project")
        if not isinstance(meta_scoped, str) or meta_scoped != raw_scoped:
            return None
    if "project" in obs_meta:
        meta_project = obs_meta.get("project")
        if not isinstance(meta_project, str) or not meta_project.strip():
            return None
        allowed_meta_projects = {raw_scoped}
        if record_project is not None:
            allowed_meta_projects.add(record_project)
        if meta_project != meta_project.strip() or meta_project not in allowed_meta_projects:
            return None

    verified_meta = dict(obs_meta)
    verified_meta["user_id"] = record_user_id
    verified_meta["scoped_project"] = raw_scoped
    if record_project is not None:
        verified_meta["project"] = record_project
    verified_meta["attribution_source"] = (
        "explicit_record" if explicit_users else "isolated_project_namespace"
    )
    if "id" in obs:
        verified_meta.setdefault("observation_id", obs["id"])
    return record_user_id, record_project, raw_scoped, verified_meta


class ClaudeMemMemory:
    """LightAgent ``MemoryProtocol`` adapter backed by a local Claude-Mem worker.

    User and project isolation is enforced across the entire ``MemoryProtocol``
    path via a collision-free per-user ``project`` namespace
    (``scoped_user_project(project, user_id)``). Returned records must carry a
    verifiable matching namespace with no missing or conflicting attribution;
    result ownership is never derived from caller arguments, and raw
    observations/timeline payloads are omitted from ``retrieve()`` results.

    By default ``auto_save=False`` so ``LightAgent.run()`` will never silently
    issue ``POST /api/memory/save`` on every chat turn; callers persist durable
    memories explicitly via ``save_memory(...)`` (or pass ``auto_save=True`` as
    a real ``bool``).
    """

    def __init__(
        self,
        *,
        project: str | None = None,
        client: ClaudeMemClient | None = None,
        base_url: str = DEFAULT_WORKER_URL,
        token: str | None = None,
        allow_remote: bool = False,
        auto_save: bool = False,
        require_explicit_user_id: bool = False,
        limit: int = 5,
    ) -> None:
        if type(auto_save) is not bool:
            raise ClaudeMemError("auto_save must be a boolean (True or False)")
        if type(require_explicit_user_id) is not bool:
            raise ClaudeMemError("require_explicit_user_id must be a boolean")
        self.project = validate_project(project) if project is not None else None
        self.client = client or ClaudeMemClient(
            base_url=base_url,
            token=token,
            allow_remote=allow_remote,
        )
        self.auto_save = auto_save
        self.require_explicit_user_id = require_explicit_user_id
        if type(limit) is bool or not isinstance(limit, int) or limit <= 0:
            raise ClaudeMemError("limit must be a positive integer")
        self.limit = min(limit, 100)

    def _resolve_scoped_project(self, user_id: Any) -> tuple[str, str]:
        clean_user = validate_project(user_id)
        return clean_user, scoped_user_project(self.project, clean_user)

    def _validate_write_metadata(
        self,
        metadata: Mapping[str, Any] | None,
        *,
        clean_user: str,
        scoped_project: str,
    ) -> dict[str, Any]:
        if metadata is None:
            merged: dict[str, Any] = {}
        else:
            if not isinstance(metadata, Mapping):
                raise ClaudeMemError("metadata must be a mapping")
            merged = dict(metadata)
            for key in ("user_id", "userId"):
                if key in merged:
                    val = merged.get(key)
                    if not isinstance(val, str) or val.strip() != clean_user:
                        raise ClaudeMemError(
                            f"conflicting or invalid ownership metadata for {key!r}"
                        )
            if "project" in merged:
                val = merged.get("project")
                allowed_projects = {scoped_project}
                if self.project is not None:
                    allowed_projects.add(self.project)
                if not isinstance(val, str) or val.strip() not in allowed_projects:
                    raise ClaudeMemError(
                        "conflicting or invalid ownership metadata for 'project'"
                    )
            if "scoped_project" in merged:
                val = merged.get("scoped_project")
                if not isinstance(val, str) or val.strip() != scoped_project:
                    raise ClaudeMemError(
                        "conflicting or invalid ownership metadata for 'scoped_project'"
                    )
        merged["user_id"] = clean_user
        merged["scoped_project"] = scoped_project
        if self.project is not None:
            merged["project"] = self.project
        return merged

    def retrieve(self, query: str, user_id: str) -> dict[str, Any]:
        """Retrieve verifiably scoped memories for ``(self.project, user_id)``."""
        _, scoped_project = self._resolve_scoped_project(user_id)
        recall = self.client.progressive_recall(
            query=query,
            project=scoped_project,
            limit=self.limit,
            include_timeline=False,
        )
        results: list[dict[str, Any]] = []
        for obs in recall.get("observations", []):
            if not isinstance(obs, Mapping):
                continue
            verified = _verify_record_scope(
                obs,
                expected_scoped_project=scoped_project,
                expected_project=self.project,
                require_explicit_user_id=self.require_explicit_user_id,
            )
            if verified is None:
                continue
            record_user_id, record_project, record_scoped_project, verified_meta = verified
            text = _observation_to_text(obs)
            if not text:
                continue
            item: dict[str, Any] = {
                "memory": text,
                "user_id": record_user_id,
                "scoped_project": record_scoped_project,
                "metadata": verified_meta,
            }
            if record_project is not None:
                item["project"] = record_project
            results.append(item)
        return {
            "results": results,
            "offline": bool(recall.get("offline", False)),
            "project": self.project,
            "scoped_project": scoped_project,
        }

    def store(
        self,
        data: str,
        user_id: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``MemoryProtocol.store`` hook; skips network save unless ``auto_save is True``."""
        clean_user, scoped_project = self._resolve_scoped_project(user_id)
        validated_metadata = self._validate_write_metadata(
            metadata,
            clean_user=clean_user,
            scoped_project=scoped_project,
        )
        if type(self.auto_save) is not bool or self.auto_save is not True:
            return {
                "stored": False,
                "skipped": True,
                "reason": "auto_save_disabled",
                "project": self.project,
                "scoped_project": scoped_project,
                "user_id": clean_user,
            }
        return self.save_memory(
            text=data,
            user_id=clean_user,
            metadata=validated_metadata,
        )

    def save_memory(
        self,
        text: str,
        user_id: str,
        *,
        title: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        cwd: str | None = None,
    ) -> dict[str, Any]:
        """Explicitly persist a durable memory to the user's isolated namespace."""
        clean_user, scoped_project = self._resolve_scoped_project(user_id)
        validated_metadata = self._validate_write_metadata(
            metadata,
            clean_user=clean_user,
            scoped_project=scoped_project,
        )
        return self.client.save_memory(
            text=text,
            project=scoped_project,
            title=title,
            metadata=validated_metadata,
            cwd=cwd,
        )


__all__ = [
    "ClaudeMemClient",
    "ClaudeMemConfig",
    "ClaudeMemError",
    "ClaudeMemMemory",
    "DEFAULT_WORKER_URL",
    "HOSTED_MCP_URL",
    "PINNED_STDIO_MCP",
    "SUPPORTED_WORKER_VERSION",
    "USER_AGENT",
    "extract_observation_ids",
    "parse_scoped_user_project",
    "redact_recursive",
    "redact_sensitive_text",
    "scoped_user_project",
    "validate_project",
    "validate_worker_url",
]
