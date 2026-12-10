# Deployment readiness (nothing deployed)

Status: **readiness assessment only.** Nothing has been deployed, no server was contacted,
and no DNS, TLS, firewall, port or production setting was changed. Production deployment is
phase P15 and needs the owner's separate, explicit authorisation
([phases/DELIVERY_PLAN.md](phases/DELIVERY_PLAN.md) P15). This file lists what P15 needs and
what is still missing, so the owner can decide.

## 1. Components to run

| Process | Entry point | State today |
|---|---|---|
| Key holder | `python -m image_inspector.keyholder` | Implemented; container wiring (own Unix user, tmpfs socket volume, read-only database mount) is P15 |
| Bot (with workers and the queue) | `python -m image_inspector` | Implemented; `compose.yaml` has this service |
| Mini App API, serving the Mini App at `/app/` | `python -m image_inspector.webapi` | Implemented; no container or reverse proxy yet |
| KMS | external provider | **Missing**: only the development emulator exists, and production refuses it |
| Off-site backup target | external provider | **Missing**: a local-directory stand-in is used in tests |

## 2. Readiness checklist

Legend: **done** (in the code and tested here), **owner** (an owner action or decision),
**P15** (deployment work, not authorised now).

| # | Item | State |
|---|---|---|
| 1 | Full gate green on the final commit (lint, format, strict types, tests) | done (see `phases/PHASE_14.md` §5) |
| 2 | Dependencies pinned with hashes; `pip-audit` clean on both locks | done |
| 3 | Container image built and scanned for OS-package vulnerabilities | **owner / P15** (no Docker daemon here; finding F-2) |
| 4 | Production KMS adapter with scheduled destruction (OPERATIONS §1) | **P15** (finding F-3) |
| 5 | Real off-site target with 6-day expiry | **P15** |
| 6 | Decision on total-server-loss recovery (finding F-1) | **owner** |
| 7 | P7–P13 manual acceptance and Closure C | **owner** (open; P8–P14 were built under the recorded waiver) |
| 8 | Real-image campaign: accuracy, cost and storage per image | **owner** (not run) |
| 9 | Mini App checked in Telegram on Android, iOS and Desktop; performance on the owner's phone | **owner** |
| 10 | Telegram script licence decision (own bridge used instead) | **owner** |
| 11 | Domain, TLS, reverse proxy, one HTTPS port for the API and Mini App; proxy must not log query strings (export tokens) | **P15** |
| 12 | Containers for key holder, bot and API with separate users | **P15** |
| 13 | Secrets supplied by the owner (bot token, processor key, pseudonym key, KMS credential); never committed | **owner / P15** |
| 14 | BotFather: Mini App URL and menu button | **owner / P15** |
| 15 | Monitoring and alerting on the declared alert events (OPERATIONS §2) | **P15** |
| 16 | Production restore drill and the real-schedule destruction checks (RECOVERY §5) | **P15** |
| 17 | Load re-measured on the target host | **P15** (P14 numbers are from a development container) |

**Verdict: not ready for production.** Items 4–6 are blocking by design (production refuses
storage without a KMS adapter), and item 7 is a gate rule.

## 3. Configuration

Every setting is in [CONFIGURATION.md](CONFIGURATION.md). Profiles: `development`, `test`,
`production`; production refuses test keys, the KMS emulator and enabling storage without a
production KMS. Exit codes are listed there and in [OPERATIONS.md](OPERATIONS.md).

## 4. Rollback

Forward-only migrations `0001`–`0006` with an automatic pre-migration copy
([OPERATIONS.md](OPERATIONS.md) §6). A release rollback restores that copy and starts the
previous release; deletions made since are re-applied from the ledger.
