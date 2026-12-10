# Phase P14 — Integration, hardening, performance, security review and DR drills

Status: **implemented, not accepted.** Started under the owner's recorded waiver of gate
rule 1 (`PHASE_7.md` §5). The manual acceptances of P7–P13 and Closure C remain open.
Nothing was deployed; no server, DNS, TLS, firewall or production setting was touched. No
real user image was used. **Exit criteria not met** (§8): finding F-1 (high) is open and
needs an owner decision, and the owner-only items are not done.

Specification: `DELIVERY_PLAN.md` P14.

## 1. Acceptance criteria and dependencies

- Dependency: P13 (`1c89a54`).
- Plan items: end-to-end flows bot → queue → passes → storage → API → frontend → export;
  real-image campaign with cost and storage per image; load tests; consolidated security
  review (IDOR suite, dependency audit, image vulnerability scan); backup, restore and key
  rotation drills including a simulated server loss; DR runbook; privacy audit; fixes only,
  each with a regression test.
- Exit criteria: results recorded honestly; no unaddressed high or critical findings; the
  DR drill meets the documented steps; owner acceptance.

## 2. Plan

1. One end-to-end test through every layer with a plaintext and log audit.
2. Adversarial image tests (property-based) on top of the earlier corpus.
3. DR drills for disk loss and total server loss.
4. A load tool for the API with the real key holder and storage.
5. Dependency audit and image scan.
6. Consolidated review and the operational documents.

## 3. What was built

| File | Purpose |
|---|---|
| `tests/test_integration_e2e.py` | Fake Telegram photo → queue → both passes (fake processor) → encrypted storage → API → Mini App in Chromium (badge, masked card) → export (ZIP with manifest, single-use link) → delete-all. After each step, every file under the data, backup and temporary roots is scanned for content markers (card number with and without separators, Persian field text, an EXIF maker string); a planted file proves the scan works. The captured logs are scanned for the markers, the Telegram user ID and image paths. |
| `tests/test_adversarial_images.py` | Hypothesis byte flips, truncation and trailing garbage, random bytes; declared-huge PNG dimensions refused without decoding; a PNG+ZIP polyglot is refused or reduced to decoded RGB pixels (the appended data never goes further). |
| `tests/test_dr_drill.py` | Data disk and local sets lost, restore from the off-site set with a fresh key holder, a purge made after the set stays purged; total server loss is refused (finding F-1). |
| `scripts/load_api.py` | Load tool: real API, key holder and storage; N users × M images; mixed reads and mark writes; reports throughput, percentiles, statuses and any foreign ID seen. |
| `docs/SECURITY_REVIEW.md` | Consolidated review and findings F-1 to F-9. |
| `docs/RECOVERY.md` | DR runbook. |
| `docs/PRIVACY.md` | Data inventory and privacy audit. |
| `docs/DEPLOYMENT.md` | Readiness checklist (nothing deployed). |
| `docs/USER_GUIDE_FA.md` | Persian user guide. |
| `docs/OPERATIONS.md` | Final development version (processes, health, exports, capacity). |
| `docs/ARCHITECTURE.md`, `docs/THREAT_MODEL.md` | Current process view; §13 consolidation. |

One fix: `image_inspector/security/validation.py` silences Pillow's non-bomb warnings
inside the decode block (finding F-10, low; found by the first full gate run of the new
property-based tests). Regression test: `test_pillow_warnings_on_damaged_tiff_do_not_escape`,
which fails without the fix. No migration was added (inventory: `0001`–`0006`).

## 4. Results

### 4.1 End-to-end and privacy audit

`test_full_flow_and_privacy_audit`: **pass** (about 3 s). No marker at rest after
processing, after export and after delete-all; no marker, user ID or image path in logs.

### 4.2 Adversarial images

10 tests. The first full gate run **failed** on two Hypothesis cases (damaged TIFFs that
make Pillow warn; finding F-10). After the fix: **pass**, also re-run three times with
random seeds. Every input is either refused with a declared error or sanitised.

### 4.3 Load (development container, not the VPS)

`uv run --frozen python scripts/load_api.py` (defaults: 20 users × 25 images, 50
concurrent clients, 20 s), 4 vCPUs, client and server in one event loop:

| Requests | Throughput | p50 | p95 | p99 | max | Statuses | Foreign IDs |
|---|---|---|---|---|---|---|---|
| 11,702 | 583.3 req/s | 79.8 ms | 114.9 ms | 197.5 ms | 591.4 ms | all 200 | 0 |

A small run (3 users × 3 images, 5 clients, 3 s) gave 1,085 req/s, p95 6.1 ms. Rate limits
were lifted for the measurement. The queue was measured in P8 (`PHASE_8.md` §4.3) and the
API with 10,000 records in P11. The Mini App budget on the owner's Android phone is an owner
item.

### 4.4 Dependency audit

`pip-audit -r requirements.lock --disable-pip --no-deps` and the same for
`requirements-dev.lock` (2026-12-10): **"No known vulnerabilities found"** for both.

### 4.5 Image vulnerability scan

**Not done.** The Docker CLI is present but no daemon is reachable ("Cannot connect to the
Docker daemon"), and no scanner (Trivy, Grype, Docker Scout) is installed. Finding F-2.

### 4.6 DR drills

| Drill | Result |
|---|---|
| Data disk and local sets lost; restore `--offsite` with a fresh key holder | **Pass**; the purge made after the set stays purged; no purged plaintext in the database files |
| Data disk and whole backup volume lost | **Refused**, exit 3, "no valid ledger copy" (finding F-1, high) |
| Earlier drills re-run in the gate: AC-K1–AC-K11, restore tests, kill, disk-full and circuit-breaker tests | Pass (see `SECURITY_REVIEW.md` §3 for the map) |

Not done here (need the real schedule or a real KMS; P15): the 30-day master-key rotation
drill on the real schedule, the 6-day set expiry and 7-day version destruction on the real
schedule, a production restore.

### 4.7 Real-image campaign, cost and storage per image

**Not done.** It needs owner-supplied images and the real image processor; neither was
available or authorised here. No accuracy, cost or storage figure per image is claimed.
The procedure for the owner: process the images on the test profile, read cost from the
usage screen and storage from «فضای ذخیره و تنظیمات», then delete all and verify the purge.

## 5. Gate

`make check` (lock-check, ruff, ruff format, mypy strict, pytest with coverage), three runs:

1. **Failed**, exit 2: 1344 passed, 2 failed, 2 skipped in 383 s; coverage 78%. The two
   failures were the Hypothesis TIFF cases of finding F-10 (fixed, with a regression test).
2. **Failed**, exit 2, at `ruff format --check` (the new regression test needed
   reformatting; no test ran).
3. **Passed**, exit 0: **1348 passed, 2 skipped in 365 s; coverage 78% (10,802
   statements)**; ruff clean; mypy: no issues in 146 source files. The two skips are the
   same environment skips as in earlier phases.

`scripts/load_api.py` is checked by ruff and by `mypy scripts/load_api.py` (clean); it is not
in the gate's mypy package list.

## 6. Limitations

- Load numbers come from a development container, not the target host (F-7).
- The end-to-end test uses a fake image processor and a fake Telegram; real services are
  owner acceptance.
- Real-schedule destruction and rotation checks need a real KMS (P15).
- The image scan was not run (F-2).

## 7. Owner actions

1. Decide on F-1 (options in `SECURITY_REVIEW.md` §4; recommendation: off-site ledger
   replication).
2. Run the real-image campaign on the test profile (§4.7).
3. Manual acceptance of P7–P14 and Closure C; Mini App on Android, iOS, Desktop.
4. Run an image scanner on the built image on a host with Docker.
5. Choose the production KMS and off-site providers (P15).

## 8. Exit criteria

| Criterion | State |
|---|---|
| Results recorded honestly | Done (this file) |
| No unaddressed high or critical findings | **Not met**: F-1 open (owner decision) |
| DR drill meets the documented recovery steps | Met for disk loss; total server loss refused (F-1) |
| Owner acceptance | **Pending** |
