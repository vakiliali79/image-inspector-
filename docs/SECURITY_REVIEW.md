# Consolidated security review (P14)

Date: 2026-12-10. Scope: the code on branch `ccr-e53f2e54-nn9xuh` after P13 (`1c89a54`)
plus the P14 tests. Reviewed against [THREAT_MODEL.md](THREAT_MODEL.md) §1–§12. This is a
development-environment review: nothing was deployed, no production host was examined, and
no real user images were used. It does not replace the owner's manual acceptance or a
production review in P15.

## 1. Method

| Area | How it was checked | Result |
|---|---|---|
| Authorization and IDOR | Route-derived suite: every API route with a foreign ID (`test_webapi.py::test_idor_every_route_with_a_foreign_id_is_404`, 21 routes); IDs in request bodies; export selection and download (`test_export.py::test_idor_and_filter_manipulation`); load test counted foreign IDs in list responses | All 404 or refused; **0** foreign IDs in 11,702 list and detail responses under load |
| End-to-end flow and privacy at rest | `tests/test_integration_e2e.py`: fake Telegram photo → queue → both passes → encrypted storage → API → Mini App (real Chromium) → export → download → delete-all; a plaintext scan of every file under the data, backup and temporary roots after each step; a self-check that the scan detects a planted leak; a log scan | Passes; no marker found at rest or in logs |
| Malformed and hostile images | `tests/test_adversarial_images.py` (Hypothesis byte flips, truncation, trailing garbage, random bytes, declared-huge dimensions, PNG+ZIP polyglot) plus the earlier corpus and worker limits (`test_validation.py`, `test_supervisor.py`, `test_containment.py`) | After fix F-10: every input is either rejected with a declared error or sanitised; no crash, hang or decode of a declared bomb |
| Failure and recovery | Earlier-phase suites (§3) re-run in the full gate; `tests/test_dr_drill.py` (new) | See §2, finding F-1 |
| Dependencies | `pip-audit -r requirements.lock --disable-pip --no-deps` and the same for `requirements-dev.lock` | "No known vulnerabilities found" (both) |
| Container image | Planned: build the runtime image and scan it | **Not done** (finding F-2) |
| Static analysis | `ruff` (including the `S` security rules), `mypy --strict`, repository hygiene (invisible and bidi characters, secrets, provider name) | Clean in the gate |
| Licences | `THIRD_PARTY_LICENSES.md`, `docs/THIRD_PARTY.md` | No GPL or AGPL runtime dependency |
| Logs | Declared, content-free events only (`test_log_schemas.py`); log scans in the integration, export and API tests | No content, user ID or image path in logs |

## 2. Findings

Severity: **critical** (exploitable now, data exposure or loss), **high** (a stated
requirement cannot be met, or data loss in a plausible incident), **medium**, **low**,
**info**. Status is one of *open (owner decision)*, *open (P15)*, *accepted*, *fixed*.

| ID | Severity | Finding | Status |
|---|---|---|---|
| F-1 | **High** | **Total server loss cannot be recovered.** If the data disk and the whole local backup volume are lost together, no live copy of the deletion ledger survives. The restore tool then refuses the off-site set (exit 3, "no valid ledger copy"), because it cannot know which deletions happened after that set; restoring it anyway could bring deleted images back. This is the fail-closed design of Plan §8.2/§8.7 and is proven by `test_dr_drill.py::test_total_server_loss_is_refused_fail_closed`. The DR requirement "restore from the off-site backup after a simulated server loss" is therefore met only when the backup volume survives (`test_data_disk_loss_restore_from_offsite`). | **Open (owner decision).** Options in §4. Not changed silently: either option changes a privacy guarantee. |
| F-2 | Medium | **No container image vulnerability scan.** This environment has the Docker CLI but no daemon, and no scanner (Trivy, Grype, Docker Scout). The Python dependencies are audited; the base image's OS packages are not. | Open (owner/P15): run a scanner on the built image before any deployment. |
| F-3 | Medium | **Production key custody does not exist yet.** There is no production KMS adapter and no real off-site target; the off-site location is a local-directory stand-in. Production refuses to enable storage until they exist (by design). | Open (P15). Not simulated as genuine. |
| F-4 | Medium | **Telegram bridge untested in real clients.** The Mini App uses its own bridge (`js/tg.js`) because Telegram's script has no licence statement. It is tested against the documented protocol in Chromium only. | Open (owner manual acceptance on Android, iOS, Desktop). |
| F-5 | Low | Export download token is in the URL; a proxy that logs URLs would record it. Single use, 10-minute life. | Open (P15: proxy must not log query paths). |
| F-6 | Low | Container separation (own Unix user per process, read-only database mount for the key holder) is not in place; separation today is by process and socket peer check. | Open (P15). |
| F-7 | Low | Load was measured on a 4-vCPU development container with client and server in one event loop, not on the target VPS. | Accepted for P14; re-measure in P15. |
| F-8 | Info | `mlock` may fail without `CAP_IPC_LOCK`; this is reported at start-up, not assumed. Key copies inside the `cryptography` library are removed only at process exit (daily recycling and hard lifetime limits bound this). | Accepted (THREAT_MODEL §5). |
| F-10 | Low | **Pillow warnings escaped the image decoder.** The property-based tests found TIFF files whose damaged tags make Pillow warn ("tag 257 had too many entries", "Corrupt EXIF data"). The image was still rejected correctly, but the warning reached stderr as an undeclared, unstructured line, and in a warnings-as-errors context it would have bypassed the decoder's rejection handling. | **Fixed** in `security/validation.py` (non-bomb warnings silenced inside the decode block; the decompression-bomb warning is still an error). Regression test `test_adversarial_images.py::test_pillow_warnings_on_damaged_tiff_do_not_escape` fails without the fix. |
| F-11 | Low | A damaged TIFF made Pillow raise `TypeError` ("Missing dimensions"), which the decoder did not catch, so the image ended as an internal error instead of a declared rejection. Found by the property-based tests during the Mini App deployment preparation. | **Fixed** (`TypeError` added to the decoder's rejection list); regression test `test_damaged_tiff_type_error_is_rejected`. |
| F-9 | Info | Accuracy and cost per image over both passes are unmeasured on real images (owner-supplied campaign not run). | Open (owner). No accuracy claim is made. |

No critical finding. One code defect was found and fixed (F-10, low), with a regression
test; the other new tests stay in the suite as regression coverage.

**Exit criterion "no unaddressed high or critical findings": not met** while F-1 is open.

## 3. Failure and recovery coverage (existing, re-run in the P14 gate)

| Requirement (DELIVERY_PLAN P14) | Evidence | Gap |
|---|---|---|
| Kill each process | `test_containment.py` (bot kill, worker kill with helper, start-up sweeps), `test_container_containment.py` (Docker host only), `test_supervisor.py` (crash, RSS cap, timeouts), `test_failure_cases.py::test_bot_killed_while_persisting`, `test_bot_storage.py` crash tests, AC-K7 (bot and key holder killed at each roll step, random kill points), `test_export.py::test_crash_during_generation`, `test_webapi.py::test_bot_restart_during_api_use` | Not repeated under load as one combined drill |
| Disk full | AC-K7 disk full during commit; `test_export.py::test_disk_full` | — |
| Provider outage | `test_queue.py::test_circuit_breaker_opens_and_recovers` | — |
| KMS outage longer than a day, restarts during it | AC-K1 (12 days), AC-K2, AC-K3; `test_bot_storage.py::test_maintenance_mode_when_key_holder_is_gone` | Emulated clock, not the real schedule |
| Lifetime limits | AC-K4 | — |
| No recovery after key destruction, with rotation | AC-K5 (rotation off and on) | A 30-day rotation drill on the real schedule is P15 |
| Restore from both locations, fresh key holder | AC-K10 restores, `test_secure_storage.py::test_restore_from_offsite_copy_only`, `test_dr_drill.py::test_data_disk_loss_restore_from_offsite` | Total loss: F-1 |
| Sets gone at 6 days, versions destroyed by 7 days | Emulator destruction schedule tests (`test_secure_storage.py`, `test_failure_cases.py`) | Verification on the real schedule against a real KMS is P15 |

## 4. Options for F-1 (owner decision)

1. **Replicate the ledger off-site on every deletion.** Each tombstone is appended to an
   off-site, append-only ledger object before the deletion is reported as done. A total
   loss then still has a ledger copy. Cost: one off-site write per deletion, and deletions
   wait for (or queue behind) the off-site target.
2. **Explicit operator override.** A restore flag that accepts the newest off-site set
   without a live ledger, after a written acknowledgement that deletions made after that set
   (at most one day) may reappear and must be repeated by the users. Cost: weakens the
   "a restore never resurrects deleted data" guarantee.
3. **Accept total loss as unrecoverable.** Keep the current behaviour and document that a
   total loss means starting empty. Cost: availability.

Recommendation: option 1. It keeps the privacy guarantee and closes the gap; it needs the
P15 off-site target to support appends or small objects.
