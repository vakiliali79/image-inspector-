# Image Inspector — VPS Requirements

> **Superseded in part (2026-12-09): DeepSeek migration.** The local OCR system (Tesseract,
> image-quality analysis, rule-based classification, the OCR report) is **retired** and has been
> removed from the code. Every image is now analysed by the external DeepSeek vision API
> (`deepseek-flash`), with no OCR and no fallback. Wherever this document describes local-only
> processing, "no paid AI APIs", OCR engines, OCR models or OCR settings, that text is
> history only. The current design is in
> [phases/DEEPSEEK_MIGRATION.md](phases/DEEPSEEK_MIGRATION.md).

Status: Phase 0 (revision 3). **The actual VPS specifications are unknown.** The figures below are planning estimates based on typical footprints of the candidate libraries and models. They are **not measurements**. They will be replaced by measured values in Phase 3 (OCR), Phase 5 (classifier) and Phase 7 (full pipeline).

## 1. Hard prerequisites

| Item | Requirement | Why |
|---|---|---|
| CPU architecture | x86_64 strongly preferred. ARM64 is possible but must be verified (wheel availability). | Paddle/ONNX/OpenCV wheels |
| CPU instruction set | AVX2 recommended (AVX minimum for the PaddlePaddle CPU wheels) | Inference speed; some wheels require AVX |
| OS | Linux with Docker Engine ≥ 24 and the Compose v2 plugin (Ubuntu 22.04/24.04 or Debian 12 typical) | Container deployment |
| Network | Outbound HTTPS to `api.telegram.org` (directly or via a configured proxy). Build-time access to PyPI, Docker Hub and the model hosts, or images built elsewhere and transferred. | Bot operation, builds |
| Inbound ports | **None** (long polling) | Attack surface |
| Disk type | SSD/NVMe | Model loading, Docker layers |

How to check (owner, read-only commands; to be run by the owner or with permission in Phase 8):

```bash
uname -m; nproc; lscpu | grep -i 'model name'
grep -o -w -E 'avx|avx2' /proc/cpuinfo | sort -u
free -h; df -h /; cat /etc/os-release | head -3
docker --version; docker compose version
docker ps --format '{{.Names}}\t{{.Image}}'   # what already runs (to avoid conflicts)
curl -sS -o /dev/null -w '%{http_code}\n' https://api.telegram.org   # reachability
```

## 2. Estimated component footprints (planning estimates)

The rows below describe *candidate* components only. No model is selected: exact model names, versions, sizes and licences are verified in Phase 3/5 (TECHNICAL_DECISIONS TD-17), and Persian capability is a hypothesis until measured.

| Component | Disk (image/models) | RAM (resident, per worker) | CPU time per 12 MP image (4 vCPU, rough) |
|---|---|---|---|
| Python + aiogram bot process | ~150 MB | ~80-150 MB | negligible |
| OpenCV-headless + NumPy + Pillow | ~150 MB | ~100-300 MB while processing | 0.3-1.5 s (quality checks) |
| Candidate: small PP-OCR-family det + rec models (Arabic-script rec, Persian capability unverified; + en) via ONNX Runtime | ~50-100 MB | ~300-700 MB | 2-8 s (depends on text density) |
| Same models via PaddlePaddle runtime | ~0.8-1.2 GB | ~600 MB-1.2 GB | similar or slower |
| PP-OCR *server* models (higher accuracy) | +100-200 MB | +0.5-1 GB | 2-4× slower than mobile |
| Tesseract 5 + `fas` + `eng` (best) | ~100-150 MB | ~100-250 MB | 1-5 s |
| Optional zero-shot classifier, CLIP-ViT-B/32-class size (ONNX fp32 / int8); only if a checkpoint passes licence verification | ~350 MB / ~90 MB | ~400-600 MB / ~200-300 MB | 0.2-1 s |
| Rules classifier (Phase 5, **measured** on the dev host, PHASE_5.md §5.4) | 0 (no model) | +5-13 MiB while classifying | 60-130 ms |
| SQLite, logs | < 100 MB | negligible | negligible |
| Docker image total (expected) | **~1.5-3 GB** | — | — |

## 3. Tiers

Concurrency = number of analysis workers. Each worker holds its own copy of the models.

### Tier L (Lite / minimum viable)

- **2 vCPU (AVX2), 2 GB RAM (+2 GB swap), 15 GB free disk**
- Lightest OCR configuration that passes Phase 3 (likely small models via ONNX Runtime, or Tesseract), rules-only classifier, 1 worker (or `WORKER_MODE=per_job` if measurements favour it), queue of 5.
- Expected latency: roughly 8-25 s per image. Not suitable if other heavy services share the VPS.

### Tier S (Standard / recommended minimum)

- **2-4 vCPU (AVX2), 4 GB RAM, 20 GB free disk**
- OCR engine selected in Phase 3, rules classifier (+ optional ML classifier if licence-cleared and RAM allows), 1 worker, queue of 10.
- Expected latency: roughly 5-15 s per image.

### Tier R (Recommended)

- **4 vCPU (AVX2), 8 GB RAM, 40 GB free SSD**
- OCR: best engine from the Phase 3 benchmark (possibly larger models), optional ML classifier on if licence-cleared, 2 workers, queue of 20.
- Expected latency: roughly 3-10 s per image. Leaves headroom for other services.

### Tier P (Comfortable / multi-user)

- **8 vCPU, 16 GB RAM, 60 GB SSD**
- 3-4 workers, both OCR engines in best-of-two mode, room for future features (PDF, larger images).

## 4. Resource budgeting rules

- RAM budget ≈ bot process (~0.2 GB) + workers × worker peak (Phase 7 measured) + tmpfs size (if used) + 20% headroom.
- Threads: `workers × intra_op_threads ≤ vCPUs`. Default `intra_op_threads = max(1, vCPUs // workers)`.
- Compose limits (`mem_limit`, `cpus`) are set to the budget so the bot cannot starve other VPS services. The values are agreed with the owner in Phase 8.
- tmpfs for `/tmp/jobs`: size = queue length × max file size × 3 (original + working copies). Example: 10 × 20 MB × 3 ≈ 600 MB. On low-RAM tiers, use a disk volume instead.
- Swap is a safety net only. Sustained swapping makes OCR unusably slow.
- Each worker is a separate OS process holding its own models. When a worker is killed (timeout, RSS cap, crash), its replacement is started only after the old process is confirmed dead, so memory is never held twice. Budget for the replacement's model-load time (measured in Phase 7).
- `pids_limit` in Compose bounds the process count (bot + workers + any helper subprocesses), so a runaway process cannot exhaust host PIDs.
- The container must use its own PID namespace (never `pid: host`). In production, immediate worker and helper containment after a bot crash relies on it together with the parent-death chain (ARCHITECTURE §11.3, L2 + L3). The Linux kernel feature `PR_SET_PDEATHSIG` is required, so workers run on Linux only.

## 5. Model deployment constraints

- Models are fetched and checksummed **at image build time**. No downloads at runtime. The container must work with egress restricted to Telegram only.
- If the VPS cannot reach the model hosts, build the image on another machine and transfer it (`docker save | ssh … docker load`, or a private registry).
- Model files are mounted read-only.
- Model versions are recorded in `models/MANIFEST.json` (name, version, licence, SHA-256, source URL) and shown in the admin `/stats`.

## 6. Coexistence with existing services

- Separate Compose project name and network. No host ports, no shared volumes, no changes to existing reverse proxies or firewall rules.
- Before Phase 8, a read-only inventory of running containers, ports and free resources is produced for owner approval.
- Rollback: `docker compose -p image-inspector down` removes only this project. Data is in a named volume.

## 7. Information needed from the owner

Please provide the outputs of the commands in §1 (or the equivalent facts): CPU model, vCPU count, AVX2 support, RAM, free disk, OS, Docker version, the list of existing services, and whether `api.telegram.org` is reachable. With these, a tier will be chosen and Phase 1 configuration defaults will be set.
