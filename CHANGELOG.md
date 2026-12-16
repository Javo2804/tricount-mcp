# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `create_expense` and `create_income` accept optional `currency` (ISO code) and `exchange_rate` (tricount-currency units per 1 unit of `currency`). Foreign entries are saved as the API expects: `amount` in the tricount currency, `amount_local` in the spent currency, plus `exchange_rate`. Verified against the live API (JPY, USD, COP).
- Write tool `create_income`: records an income (money received, e.g. a benefit), split in equal
  parts among members. Amounts are stored as positive values, as the official app does for
  incomes. Same preview / `confirm=true` flow as the other write tools.
- `get_tricount_summary` reports `cantidad_ingresos` and `ingreso_total`; `list_expenses` reports
  `total_ingresos_filtrados`; `get_member_detail` reports `ingresos_recibidos` and
  `ingresos_que_le_corresponden`.
- `test_write.py` covers incomes (preview, balances, totals and listing).

### Fixed

- Incomes were counted as expenses: they subtracted from `gasto_total`, `total_gastos_filtrados`,
  a member's `total_pagado` and their share, and were counted in `cantidad_gastos`. Totals now
  only include expenses, and incomes are shown with a positive amount in listings.


## [0.1.2] - 2026-11-23

### Fixed

- Every call failed with `422 Please update your app to unlock our newest features and
  enhancements`: the Tricount API no longer accepts app version 7.0.7. The default
  `User-Agent` now reports version 8.20.0 (still overridable with `TRICOUNT_USER_AGENT`).


## [0.1.1] - 2026-09-28

Documentation-only release, so the PyPI page shows the current install instructions.

### Changed

- Install instructions use `uvx tricount-mcp` from PyPI instead of installing from the GitHub
  repository (README, README.es and both quick start guides).


## [0.1.0] - 2026-09-28

First public release.

### Added

- Read tools: `connect_tricount`, `get_tricount_summary`, `list_expenses`, `get_member_detail`.
- Write tools: `create_expense` (equal split, exact amounts or ratios; standard or custom
  categories), `create_reimbursement` and `delete_entry`.
- Two-step writes: every write returns a preview first and only saves with `confirm=true`.
- Required `acting_as` on writes, validated against the tricount's members.
- Usage guide sent to any MCP client on connect (ask for the link, ask who the user is, confirm
  before saving).
- Splits in whole currency units, so shares always add up to the total.
- Local (stdio) and HTTP (streamable HTTP, stateless) modes, plus a `Dockerfile`.
- Audit log of confirmed writes as JSON on stderr (Cloud Logging on Cloud Run).
- Install with `uvx`, quick start guides in English and Spanish.

[0.1.2]: https://github.com/Javo2804/tricount-mcp/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/Javo2804/tricount-mcp/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/Javo2804/tricount-mcp/releases/tag/v0.1.0