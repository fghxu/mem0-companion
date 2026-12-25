"""Small, deterministic entity helpers used by reinforcement and Dream analysis."""
from __future__ import annotations

import re

_ERROR_RE = re.compile(
    r"\b(?:[45]\d\d|0x[0-9a-fA-F]{4,}|[A-Z][A-Za-z]+(?:Error|Exception)|"
    r"E[A-Z0-9]{3,}|exit code \d+|errno \d+|HTTP \d{3})\b"
)
_NEGATIONS = {
    "not", "never", "no", "disable", "disabled", "false", "off", "without",
    "except", "don't", "cannot",
}
_NUMBER_RE = re.compile(r"(?<![\w.])\d+(?:\.\d+)*(?![\w.])")
_VERSION_RE = re.compile(r"\b\d+\.\d+(?:\.\d+)*\b")
_PORT_RE = re.compile(r":\d{2,5}\b|\bport\s+\d{2,5}\b", re.IGNORECASE)
_ENV_RE = re.compile(r"\b[A-Z][A-Z0-9_]{3,}\b")
_FILE_RE = re.compile(r"\b[\w.-]+\.[A-Za-z0-9]{1,10}\b")
_URL_RE = re.compile(r"\bhttps?://[^\s]+", re.IGNORECASE)
_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|\\\\|/)(?:[^\s]+)")
_FLAG_RE = re.compile(r"(?<!\w)--?[A-Za-z][\w-]*")
_BACKTICK_RE = re.compile(r"`([^`]+)`")


def extract(text: str) -> set[str]:
    """Return lower-cased technical tokens without importing an LLM stack."""
    text = str(text or "")
    found: set[str] = set()
    found.update(match.group(1).strip().lower() for match in _BACKTICK_RE.finditer(text))
    found.update(match.group(0).lower() for match in _URL_RE.finditer(text))
    found.update(match.group(0).lower() for match in _PATH_RE.finditer(text))
    found.update(match.group(0).lower() for match in _FLAG_RE.finditer(text))
    found.update(match.group(0).lower() for match in _VERSION_RE.finditer(text))
    found.update(match.group(0).lower() for match in _PORT_RE.finditer(text))
    found.update(match.group(0).lower() for match in _ENV_RE.finditer(text))
    found.update(match.group(0).lower() for match in _FILE_RE.finditer(text))
    found.update(match.group(0).lower() for match in _ERROR_RE.finditer(text))
    found.update(match.group(0).lower() for match in _PORT_RE.finditer(text))
    return {value for value in found if value}


def numeric_literals(text: str) -> set[str]:
    return {match.group(0) for match in _NUMBER_RE.finditer(str(text or ""))}


def negations(text: str) -> set[str]:
    words = set(re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", str(text or "").lower()))
    return words & _NEGATIONS


def error_tokens(text: str) -> set[str]:
    tokens = {match.group(0).lower() for match in _ERROR_RE.finditer(str(text or ""))}
    for match in _ERROR_RE.finditer(str(text or "")):
        value = match.group(0)
        if value.upper().startswith("HTTP "):
            tokens.add(value.split()[-1])
    return tokens


def conflicts(a: str, b: str) -> bool:
    if bool(negations(a)) != bool(negations(b)):
        return True
    left = numeric_literals(a)
    right = numeric_literals(b)
    return bool(left and right and left != right)


def new_entities(new: str, old: str) -> set[str]:
    return extract(new) - extract(old)


def user_evidence(user_msgs, text: str) -> bool:
    entities = extract(text)
    errors = error_tokens(text)
    for message in user_msgs or ():
        if isinstance(message, dict):
            message = message.get("content", "")
        message = str(message or "")
        if len(entities & extract(message)) >= 2:
            return True
        if errors & error_tokens(message):
            return True
    return False


__all__ = [
    "extract", "numeric_literals", "negations", "error_tokens", "conflicts",
    "new_entities", "user_evidence",
]
