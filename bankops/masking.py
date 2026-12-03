"""Mask sensitive values before anything is stored or sent to an LLM."""
import re

_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
     "[PRIVATE_KEY]"),
    (re.compile(r"\beyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]{5,}"), "[TOKEN]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [TOKEN]"),
    (re.compile(
        r"(?i)((?:password|passwd|pwd|secret|client_secret|api[_-]?key|access[_-]?token|token)"
        r"[\"']?\s*[=:]\s*[\"']?)(?!\[)[^\s;,\"'&}]+"), r"\1[SECRET]"),
    (re.compile(r"\b(?:AIza[\w-]{30,}|sk-[\w-]{16,}|gsk_[A-Za-z0-9]{16,})"), "[TOKEN]"),
    (re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), "[EMAIL]"),
    (re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?\b"), "[IBAN]"),
    (re.compile(r"\b\d{5}-\d{7}-\d\b"), "[CNIC]"),
    (re.compile(r"(?<![\w-])(?:\d{4}[ -]){3}\d{1,7}(?![\w-])"), "[CARD]"),
    (re.compile(r"(?<![\w.])(?:\+92|0)3\d{2}[- ]?\d{7}(?!\d)"), "[PHONE]"),
    # CNIC without dashes, then any other long digit run (account / card numbers).
    (re.compile(r"(?i)\b(cnic\W{0,3})\d{13}\b"), r"\1[CNIC]"),
    # TXN-/REF- style identifiers survive because of the hyphen lookbehind.
    (re.compile(r"(?<![\w.-])\d{10,19}(?![\w-]|\.\d)"), "[ACCOUNT]"),
]


def mask(text: str) -> str:
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


def mask_obj(value):
    """Mask every string inside a JSON-like structure."""
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, list):
        return [mask_obj(v) for v in value]
    if isinstance(value, dict):
        return {k: mask_obj(v) for k, v in value.items()}
    return value


def contains_secret(text: str) -> bool:
    return mask(text) != text
