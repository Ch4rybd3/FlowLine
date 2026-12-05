"""Artifact family classification from ``artifact_mapping.yaml`` (cahier des charges §4.5).

Runs in the orchestrator (trusted), on paths and signatures it observed itself
while importing extracted files. A family is only a routing label: nothing is
parsed. A file that matches no family is *unrecognized*: it is reported in the
inventory and never processed (ADR-0014).

Glob syntax (case-insensitive, '/'-separated relative paths):
``**/`` any number of directories (including none), ``*`` any characters except
'/', ``?`` one character except '/', ``[...]`` a character class.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from flowline.core.config import ArtifactMappingConfig, FamilyRule


def glob_to_regex(glob: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:[^/]*/)*")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        elif glob[i] == "[":
            end = glob.find("]", i + 2)
            if end == -1:
                out.append(re.escape("["))
                i += 1
                continue
            body = glob[i + 1 : end]
            negate = body.startswith("!")
            body = body[1:] if negate else body
            body = body.replace("\\", "\\\\").replace("^", "\\^")
            out.append(f"[{'^' if negate else ''}{body}]")
            i = end + 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class _CompiledRule:
    family: str
    patterns: tuple[re.Pattern[str], ...]
    magic: bytes | None
    evidence_kinds: frozenset[str]


@dataclass(frozen=True)
class Classification:
    families: tuple[str, ...]
    note: str = ""


class Classifier:
    def __init__(self, mapping: ArtifactMappingConfig) -> None:
        self.rules = tuple(self._compile(rule) for rule in mapping.families)

    @staticmethod
    def _compile(rule: FamilyRule) -> _CompiledRule:
        return _CompiledRule(
            family=rule.id,
            patterns=tuple(glob_to_regex(g) for g in rule.path_globs),
            magic=bytes.fromhex(rule.magic_hex) if rule.magic_hex else None,
            evidence_kinds=frozenset(rule.evidence_kinds),
        )

    def classify_file(self, path: str, head: bytes) -> Classification:
        """Families of an extracted file: a path glob must match and, when the rule
        declares a signature, the file must start with it."""
        families: list[str] = []
        mismatched: list[str] = []
        for rule in self.rules:
            if not any(p.match(path) for p in rule.patterns):
                continue
            if rule.magic is not None and not head.startswith(rule.magic):
                mismatched.append(rule.family)
                continue
            families.append(rule.family)
        note = ""
        if mismatched and not families:
            note = "path matches " + ", ".join(mismatched) + " but the file signature differs"
        return Classification(tuple(families), note)

    def classify_evidence(self, kind: str) -> tuple[str, ...]:
        """Families of an evidence item taken as a whole (disk or memory image)."""
        return tuple(r.family for r in self.rules if kind in r.evidence_kinds)
