"""API load measurement (P14). Development tool; never run against production.

    uv run --frozen python scripts/load_api.py [--users 20] [--images 25] [--clients 50]
        [--seconds 20]

Starts the real API process stack of the tests (key holder, KMS emulator, SQLite, the
aiohttp app on 127.0.0.1) with synthetic seeded users, then runs concurrent clients that
mix the Mini App's read requests (dashboard, lists, details, thumbnails) with a share of
writes (review marks). Prints throughput, latency percentiles, status counts and whether
any response carried another user's ID. Numbers describe the machine it runs on only.
"""

import argparse
import asyncio
import contextlib
import json
import random
import statistics
import sys
import tempfile
import time
from collections import Counter
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from aiohttp.test_utils import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from image_inspector.webapi.ratelimit import RateLimiter
from tests.api_support import USER_A, Api, init_data, open_api, seed
from tests.kh_harness import harness


@dataclass
class Load:
    client: TestClient  # type: ignore[type-arg]
    owned: dict[int, set[str]]
    tokens: dict[int, str]
    stop: float
    latencies: list[float] = field(default_factory=list)
    statuses: Counter[int] = field(default_factory=Counter)
    foreign_ids_seen: int = 0

    async def worker(self, n: int) -> None:
        rnd = random.Random(n)  # noqa: S311 - a workload mix, not security
        uids = sorted(self.owned)
        while time.monotonic() < self.stop:
            uid = rnd.choice(uids)
            image = rnd.choice(sorted(self.owned[uid]))
            method, path, body = rnd.choice(MIX)
            path = path.replace("{id}", image)
            started = time.perf_counter()
            resp = await self.client.request(
                method, "/api/v1" + path, json=body,
                headers={"Authorization": "Bearer " + self.tokens[uid]},
            )  # fmt: skip
            data = await resp.read()
            self.latencies.append(time.perf_counter() - started)
            self.statuses[resp.status] += 1
            if path == "/images" and resp.status == 200:
                ids = {i["id"] for i in json.loads(data)["items"]}
                self.foreign_ids_seen += len(ids - self.owned[uid])


MIX: list[tuple[str, str, dict[str, str] | None]] = [
    ("GET", "/dashboard?range=30d", None), ("GET", "/images", None),
    ("GET", "/records", None), ("GET", "/images/{id}", None),
    ("GET", "/images/{id}/thumb", None), ("GET", "/review-queue", None),
    ("GET", "/usage?range=30d", None), ("GET", "/jobs", None),
    ("POST", "/images/{id}/marks", {"mark": "reviewed"}),
]  # fmt: skip


async def run(users: int, images: int, clients: int, seconds: float) -> dict[str, object]:
    with tempfile.TemporaryDirectory() as tmp, harness(Path(tmp) / "h") as h:
        h.start_kh()
        async with contextlib.aclosing(cast(AsyncGenerator[Api], open_api(h))) as apis:
            api = await anext(apis)
            ctx = api.ctx
            ctx.is_allowed = lambda _uid: True
            for name in ("ip_limiter", "user_limiter", "write_limiter", "session_limiter"):
                setattr(ctx, name, RateLimiter(ctx.clock, 10**9))
            owned: dict[int, set[str]] = {}
            tokens: dict[int, str] = {}
            for uid in [USER_A + 10 + i for i in range(users)]:
                owned[uid] = {seed(api.bot, api.key(uid)).image for _ in range(images)}
                launch = init_data(uid, auth_date=ctx.clock.now())
                r = await api.client.post("/api/v1/session", json={"init_data": launch})
                tokens[uid] = (await r.json())["token"]
            load = Load(api.client, owned, tokens, time.monotonic() + seconds)
            began = time.monotonic()
            await asyncio.gather(*(load.worker(n) for n in range(clients)))
            elapsed = time.monotonic() - began
    q = statistics.quantiles(load.latencies, n=100)
    return {
        "users": users, "images_per_user": images, "clients": clients,
        "seconds": round(elapsed, 1), "requests": len(load.latencies),
        "requests_per_second": round(len(load.latencies) / elapsed, 1),
        "p50_ms": round(q[49] * 1000, 1), "p95_ms": round(q[94] * 1000, 1),
        "p99_ms": round(q[98] * 1000, 1), "max_ms": round(max(load.latencies) * 1000, 1),
        "statuses": dict(load.statuses), "foreign_ids_seen": load.foreign_ids_seen,
    }  # fmt: skip


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--users", type=int, default=20)
    p.add_argument("--images", type=int, default=25)
    p.add_argument("--clients", type=int, default=50)
    p.add_argument("--seconds", type=float, default=20)
    a = p.parse_args()
    print(json.dumps(asyncio.run(run(a.users, a.images, a.clients, a.seconds)), indent=1))


if __name__ == "__main__":
    main()
