"""A frozen copy of the secret masking that scripts/question_log.py installed on 2026-12-21 (main 3212cca).

The masking tests use it as the oracle: every character it masks must stay masked in scripts/question_log.py unless a
named restore rule shows it. Do not change it to follow the live file; it records what was hidden before."""

from __future__ import annotations

import re

_MASK = "[masked]"
_SECRET_WORDS = (
    r"password|passwd|passphrase|pwd|secret|token|api[_ -]?key|access[_ -]?key|client[_ -]?secret|"
    r"private[_ -]?key|authorization|otp|비밀번호|비번|암호|토큰|비밀값|비밀\s?키|접속\s?키|인증\s?번호|인증\s?코드"
)
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"),
    re.compile(r"(?i)\bbearer\s+\S+"),
    re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/=]{8,}"),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat|glpat|xox[abpors])[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(rf"(?i)(?:{_SECRET_WORDS})[\"']?\s*(?:[:=]|은|는|이|가|으로|로)?\s*[\"']?\s*[^\s\"',]+"),
    re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"),
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),
)


def mask_secrets(text: str) -> str:
    masked = text

    for pattern in _SECRET_PATTERNS:
        masked = pattern.sub(_MASK, masked)
    return masked
