"""Archive entry names: sanitization and collision handling (ADR-0011, ADR-0017).

Names come from hostile archives. Rules:

- NUL byte, ``..`` component, empty result, over-long component or path: entry
  refused (never written), with a trace;
- absolute paths and drive letters: neutralized (made relative), traced;
- control, format (bidi, zero-width), surrogate (undecodable bytes) and other
  non-printable characters, and surrounding whitespace: replaced by ``_``, traced;
- the original name is always kept, escaped, in the inventory.

Collisions (exact, by case or by Unicode normalization) never overwrite: the
later entry is renamed deterministically (``name~2.ext``) and traced.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from flowline.core.models import validate_path_segment

_DRIVE = re.compile(r"^[A-Za-z]:")
REPLACEMENT = "_"


@dataclass(frozen=True)
class SanitizedName:
    components: tuple[str, ...] | None  # None: refused
    sanitized: bool
    reason: str


def escape_name(name: str) -> str:
    """Printable, lossless-enough representation of an original name."""
    out: list[str] = []
    for char in name:
        category = unicodedata.category(char)
        if category == "Cs":  # undecodable byte kept by surrogateescape
            out.append(f"\\x{ord(char) - 0xDC00:02x}")
        elif category[0] == "C" or char == "\\":
            out.append(char.encode("unicode_escape").decode("ascii"))
        else:
            out.append(char)
    return "".join(out)[:4096]


def _clean_component(component: str) -> tuple[str, bool]:
    changed = False
    chars = []
    for char in component:
        if unicodedata.category(char)[0] == "C":
            chars.append(REPLACEMENT)
            changed = True
        else:
            chars.append(char)
    cleaned = "".join(chars)
    stripped = cleaned.strip()
    if stripped != cleaned:
        lead = len(cleaned) - len(cleaned.lstrip())
        trail = len(cleaned) - len(cleaned.rstrip())
        cleaned = REPLACEMENT * lead + stripped + REPLACEMENT * trail
        changed = True
    return cleaned, changed


def sanitize(
    name: str,
    *,
    backslash_is_separator: bool,
    max_name_bytes: int,
    max_path_bytes: int,
) -> SanitizedName:
    if "\x00" in name:
        return SanitizedName(None, False, "NUL byte in name")
    reasons: list[str] = []
    value = name
    if "\\" in value:
        value = value.replace("\\", "/" if backslash_is_separator else REPLACEMENT)
        reasons.append("backslash normalized")
    if _DRIVE.match(value):
        value = value[2:]
        reasons.append("drive letter removed")
    if value.startswith("/"):
        value = value.lstrip("/")
        reasons.append("absolute path made relative")
    parts = value.split("/")
    if ".." in parts:
        return SanitizedName(None, bool(reasons), "path traversal ('..')")
    kept = [p for p in parts if p not in ("", ".")]
    if len(kept) != len([p for p in parts if p != ""]):
        reasons.append("'.' component removed")
    components: list[str] = []
    for part in kept:
        cleaned, changed = _clean_component(part)
        if changed:
            reasons.append("unsafe characters replaced")
        if len(cleaned.encode("utf-8")) > max_name_bytes:
            return SanitizedName(None, bool(reasons), "path component too long")
        components.append(cleaned)
    if not components:
        return SanitizedName(None, bool(reasons), "empty name")
    if len("/".join(components).encode("utf-8")) > max_path_bytes:
        return SanitizedName(None, bool(reasons), "path too long")
    for component in components:
        validate_path_segment(component)  # invariant: guaranteed by the cleaning above
    unique_reasons = list(dict.fromkeys(reasons))
    return SanitizedName(tuple(components), bool(reasons), "; ".join(unique_reasons))


def _key(component: str) -> str:
    return unicodedata.normalize("NFC", component).casefold()


def _renamed(name: str, counter: int, max_name_bytes: int) -> str:
    if "." in name[1:]:
        stem, ext = name.rsplit(".", 1)
        suffix = f"~{counter}.{ext}"
    else:
        stem, suffix = name, f"~{counter}"
    while len((stem + suffix).encode("utf-8")) > max_name_bytes and stem:
        stem = stem[:-1]
    return (stem or "_") + suffix


class Namespace:
    """Names already used in the extracted tree, compared case- and normalization-
    insensitively, so that the tree is portable and nothing is ever overwritten."""

    def __init__(self, max_name_bytes: int) -> None:
        self.max_name_bytes = max_name_bytes
        # (parent actual path, key) -> (actual name, is_dir)
        self._entries: dict[tuple[tuple[str, ...], str], tuple[str, bool]] = {}

    def _free_name(self, parent: tuple[str, ...], name: str) -> str:
        counter = 2
        while True:
            candidate = _renamed(name, counter, self.max_name_bytes)
            if (parent, _key(candidate)) not in self._entries:
                return candidate
            counter += 1

    def claim(self, components: tuple[str, ...]) -> tuple[tuple[str, ...], bool]:
        """Reserve a file path. Returns the actual components and whether renamed."""
        renamed = False
        parent: tuple[str, ...] = ()
        for directory in components[:-1]:
            existing = self._entries.get((parent, _key(directory)))
            if existing is not None and existing[1]:
                actual = existing[0]
            else:
                actual = directory if existing is None else self._free_name(parent, directory)
                renamed = renamed or existing is not None
                self._entries[(parent, _key(actual))] = (actual, True)
            parent = (*parent, actual)
        name = components[-1]
        if (parent, _key(name)) in self._entries:
            name = self._free_name(parent, name)
            renamed = True
        self._entries[(parent, _key(name))] = (name, False)
        return (*parent, name), renamed

    def claim_directory(self, parent: tuple[str, ...], name: str) -> tuple[str, ...]:
        """Reserve a new directory under an existing actual parent (nested extraction)."""
        if (parent, _key(name)) in self._entries:
            name = self._free_name(parent, name)
        self._entries[(parent, _key(name))] = (name, True)
        return (*parent, name)
