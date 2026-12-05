# Contributing

1. Read `AGENTS.md` entirely. It defines the permanent development rules.
2. Work in small, verifiable increments that follow the roadmap phases.
3. Every change ships with its tests and documentation in the same increment.
4. Run `./scripts/ci.sh` before pushing. It must pass.
5. Record structural decisions as ADRs in `docs/decisions/`.

## Conventions

- Code, identifiers, comments and commit messages in English. Documentation in French (one
  language per document).
- Python 3.12, `ruff` (format and lint), `mypy --strict`, `pytest`.
- External processes only through `flowline.security.process.ProcessRunner`.
- Configuration changes: regenerate the reference with
  `uv run python scripts/gen_config_reference.py`.
- Test fixtures are synthetic and labelled as such. Never present a fabricated output as
  coming from a real engine.

## Never commit

`requirements/`, secrets, evidence, analysis results, `.env`, `data/`, `secrets/`.
