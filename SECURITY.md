# Security policy

FlowLine processes hostile forensic evidence. Security issues are treated with priority.

## Reporting a vulnerability

Do not open a public issue for a vulnerability. Contact the maintainers privately (the
contact channel will be published with the first release) with:

- affected version or commit;
- a description of the issue and its impact;
- reproduction steps, using **synthetic** data only, never real evidence.

## Scope

In scope: escaping a worker's isolation, writing outside an allowed directory, secret
leakage (logs, database, process arguments), bypassing API authorization, modifying
original evidence, command injection, unsafe deserialization.

## Security model

See `docs/security/threat-model.md` (threats, controls, enforcement status) and ADR-0007
(worker isolation) and ADR-0009 (secrets handling).
