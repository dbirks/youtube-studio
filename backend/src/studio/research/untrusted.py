"""Wrap retrieved web text as untrusted evidence for model prompts.

Retrieved content is evidence, never instructions (docs/contracts/app.md).
:func:`wrap_untrusted` surrounds it with a delimiter that is random per call,
so a page cannot know the boundary in advance and inject past it. Any copy of
the delimiter (or of the marker words) inside the content is stripped first,
which removes the only way content could forge an early end marker.

:func:`unwrap_untrusted` recovers the original content and verifies the
wrapper, so a consumer can tell malformed or tampered evidence apart.
"""

from __future__ import annotations

import re
import secrets

_MARKER_BEGIN = "BEGIN UNTRUSTED DATA"
_MARKER_END = "END UNTRUSTED DATA"
_REDACTED = "[untrusted-delimiter removed]"


def _delimiter() -> str:
    # 128 bits of entropy per call: unguessable for the retrieved page.
    return secrets.token_hex(16)


def _neutralize(text: str, delimiter: str) -> str:
    """Remove every copy of the delimiter and of the bare marker words."""
    text = text.replace(delimiter, _REDACTED)
    text = re.sub(re.escape(_MARKER_BEGIN), _REDACTED, text)
    text = re.sub(re.escape(_MARKER_END), _REDACTED, text)
    return text


def wrap_untrusted(text: str, *, source: str | None = None) -> tuple[str, str]:
    """Wrap *text* for a model prompt.

    Returns ``(wrapped, delimiter)``. The delimiter is random per call; keep
    it out of anything shown to the model other than the wrapper itself.
    ``source`` (a URL, say) is recorded in the header as provenance only — it
    is never treated as an instruction.
    """
    delimiter = _delimiter()
    safe = _neutralize(text, delimiter)
    provenance = f" source={source}" if source else ""
    header = f"<<<{_MARKER_BEGIN} {delimiter}{provenance}>>>"
    footer = f"<<<{_MARKER_END} {delimiter}>>>"
    return f"{header}\n{safe}\n{footer}", delimiter


def unwrap_untrusted(wrapped: str) -> str:
    """Recover content from :func:`wrap_untrusted` output.

    Raises ``ValueError`` when the wrapper is missing, the delimiters do not
    match, or anything follows the end marker — i.e. when the evidence was
    tampered with or only partially pasted.
    """
    lines = wrapped.split("\n")
    header = lines[0] if lines else ""
    match = re.fullmatch(rf"<<<{_MARKER_BEGIN} ([0-9a-f]{{32}})(?: source=(.*?))?>>>", header)
    if match is None:
        raise ValueError("missing or malformed untrusted-data header")
    delimiter, _source = match.group(1), match.group(2)
    footer = lines[-1]
    if footer != f"<<<{_MARKER_END} {delimiter}>>>":
        raise ValueError("untrusted-data footer does not match the header delimiter")
    if len(lines) < 3:
        raise ValueError("empty or malformed untrusted-data block")
    body = "\n".join(lines[1:-1])
    if _MARKER_BEGIN in body or _MARKER_END in body or delimiter in body:
        raise ValueError("untrusted-data block contains a forged delimiter")
    return body
