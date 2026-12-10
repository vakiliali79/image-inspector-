"""Shared harness for the Mini App API tests (P11, P12).

The bot side (owner of the schema, bootstraps the keys) and the API side (``owner=False``,
``SecureStorage.attach``) open the same database file through separate connections, with
the real key-holder and KMS-emulator processes, as in production.
"""

import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer

from image_inspector.export.manager import ExportManager
from image_inspector.review.schema import parse_review
from image_inspector.review.validate import validate
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.storage.db import DB_FILENAME, AsyncDatabase, Database
from image_inspector.storage.records import RecordStore
from image_inspector.storage.secure import SecureStorage
from image_inspector.webapi.app import ApiContext, create_app
from image_inspector.webapi.auth import SessionStore, derive_webapp_secret
from image_inspector.webapi.ratelimit import RateLimiter
from tests.kh_harness import Harness, open_storage

BOT_TOKEN = "123456:TEST-token-for-webapp-secret-derivation"
WEBAPP_KEY = derive_webapp_secret(BOT_TOKEN)
PSEUDONYM = "test-" + "p" * 40
USER_A = 1001
USER_B = 2002
USER_DENIED = 3003
AI_AMOUNT = "21125000"
VALID_CARD = "6037991234567893"
ORIGINAL_MARKER = b"ORIGINAL-EXIF-GPS-MARKER-9f1c"
PREPARED = b"\xff\xd8\xff\xe0PREPARED-DERIVATIVE"
THUMB = b"\xff\xd8\xff\xe0THUMB-DERIVATIVE"
PASS1 = f"amount: {AI_AMOUNT}\ndestination card: {VALID_CARD}\n"
REVIEW = json.dumps(
    {
        "corrected_text": PASS1,
        "records": [
            {"kind": "receipt", "fields": [{"name": "amount", "value": AI_AMOUNT,
                                            "status": "readable", "evidence": AI_AMOUNT}],
             "classification": {"receipt_category": "card_to_card"}},
            {"kind": "card", "fields": [{"name": "card_number", "value": VALID_CARD,
                                         "status": "readable", "evidence": VALID_CARD}],
             "classification": {"card_role": "destination", "card_visibility": "full"},
             "evidence": {"role": "destination card"}},
        ],
        "quality": {"processing_status": "readable", "issues": []},
    },
    ensure_ascii=False,
)  # fmt: skip


def init_data(
    user_id: int, *, auth_date: float | None = None, key: bytes = WEBAPP_KEY, **extra: str
) -> str:
    fields = {
        "auth_date": str(int(time.time() if auth_date is None else auth_date)),
        "query_id": "AAH-test",
        "user": json.dumps({"id": user_id, "first_name": "T"}, separators=(",", ":")),
        **extra,
    }
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    fields["hash"] = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


@dataclass
class Seeded:
    image: str
    job: str
    receipt: str
    card: str
    amount: str
    card_number: str


def seed(storage: SecureStorage, user_key: str) -> Seeded:
    vault = storage.vault
    image_id, job = vault.store_image(
        user_key, source="photo", fmt="JPEG", width=10, height=10,
        original=ORIGINAL_MARKER, prepared=PREPARED, thumb=THUMB,
    )  # fmt: skip
    vault.record_extraction(user_key, job, PASS1)
    review = parse_review(REVIEW)
    assert review is not None
    receipt, card = RecordStore(vault).store_review(
        user_key, job, review, validate(PASS1, review), prompt_version="pass2-v1"
    )
    vault.finish_job(user_key, job, status="ok", reason=None, pass2="ok")

    def field_id(record_id: str) -> str:
        row = vault.conn.execute(
            "SELECT id FROM extracted_fields WHERE record_id = ?", (record_id,)
        ).fetchone()
        return str(row[0])

    return Seeded(image_id, job, receipt, card, field_id(receipt), field_id(card))


@dataclass
class Api:
    h: Harness
    bot_db: Database
    bot: SecureStorage
    db: AsyncDatabase
    ctx: ApiContext
    client: TestClient  # type: ignore[type-arg]
    pseudonymizer: Pseudonymizer
    a: Seeded
    b: Seeded
    tokens: dict[int, str] = field(default_factory=dict)

    def key(self, user_id: int) -> str:
        return self.pseudonymizer.user_key(user_id)

    async def login(self, user_id: int) -> str:
        data = init_data(user_id, auth_date=self.ctx.clock.now())
        resp = await self.client.post("/api/v1/session", json={"init_data": data})
        assert resp.status == 200, await resp.text()
        token = str((await resp.json())["token"])
        self.tokens[user_id] = token
        return token

    def auth(self, user_id: int = USER_A) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[user_id]}"}

    async def get(self, path: str, user_id: int = USER_A, **kw: Any) -> Any:
        return await self.client.get("/api/v1" + path, headers=self.auth(user_id), **kw)

    async def post(self, path: str, body: object = None, user_id: int = USER_A) -> Any:
        return await self.client.post(
            "/api/v1" + path, json={} if body is None else body, headers=self.auth(user_id)
        )

    async def patch(self, path: str, body: object, user_id: int = USER_A) -> Any:
        return await self.client.patch("/api/v1" + path, json=body, headers=self.auth(user_id))


def make_context(
    storage: SecureStorage, db: AsyncDatabase, pseudonymizer: Pseudonymizer, **limits: int
) -> ApiContext:
    clock = storage.clock
    return ApiContext(
        db=db, storage=storage, sessions=SessionStore(clock), pseudonymizer=pseudonymizer,
        webapp_key=WEBAPP_KEY, is_allowed=lambda uid: uid in (USER_A, USER_B), clock=clock,
        quota_bytes=2 * 1024**3,
        limits={"daily_images": 50, "monthly_images": 1000, "monthly_cost_ceiling_usd": None,
                "storage_quota_bytes": 2 * 1024**3},
        ip_limiter=RateLimiter(clock, limits.get("ip", 100_000)),
        user_limiter=RateLimiter(clock, limits.get("user", 100_000)),
        write_limiter=RateLimiter(clock, limits.get("write", 100_000)),
        session_limiter=RateLimiter(clock, limits.get("session", 100_000)),
        exports=ExportManager(db, storage, clock, max_images=500, max_bytes=10 * 1024**2),
    )  # fmt: skip


async def open_api(h: Harness, **limits: int) -> AsyncIterator[Api]:
    pseudonymizer = Pseudonymizer(PSEUDONYM.encode())
    bot_db, bot = open_storage(h)
    assert isinstance(bot_db, Database)
    assert isinstance(bot, SecureStorage)
    a = seed(bot, pseudonymizer.user_key(USER_A))
    b = seed(bot, pseudonymizer.user_key(USER_B))
    db = AsyncDatabase(Database(h.data_dir / DB_FILENAME, owner=False))
    await db.open()
    api_storage = SecureStorage(
        conn=db.sync.connection, clock=h.clock, kh=h.client(), data_dir=h.data_dir,
        backup_dir=h.data_dir, offsite_dir=None, roll_offset=0.0, app_env="test",
    )  # fmt: skip
    await db.run(api_storage.attach)
    ctx = make_context(api_storage, db, pseudonymizer, **limits)
    await ctx.exports.start()
    client = TestClient(TestServer(create_app(ctx, background=False)))
    await client.start_server()
    api = Api(h, bot_db, bot, db, ctx, client, pseudonymizer, a, b)
    try:
        yield api
    finally:
        await ctx.exports.stop()
        await client.close()
        await db.close()
        bot_db.close()
