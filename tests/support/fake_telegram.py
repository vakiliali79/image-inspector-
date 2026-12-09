"""A fake aiogram session: no network. Records every Bot API call."""

import asyncio
import itertools
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageReplyMarkup,
    EditMessageText,
    GetFile,
    SendChatAction,
    SendDocument,
    SendMessage,
    TelegramMethod,
)
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    Chat,
    Document,
    File,
    Message,
    PhotoSize,
    Sticker,
    Update,
    User,
)

TOKEN = "987654321:AAFakeTokenForTestsOnly_abcdefghijk"
NOW = datetime(2026, 1, 1, tzinfo=UTC)


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        self.files: dict[str, bytes] = {}  # file_id -> content
        self.reported_sizes: dict[str, int | None] = {}
        self.stream_urls: list[str] = []
        self.fail_methods: set[type] = set()
        self.documents: list[tuple[str, bytes, str | None]] = []  # name, data, caption
        self.download_error: Exception | None = None
        self.download_hang: asyncio.Event | None = None
        self._ids = itertools.count(1000)

    async def close(self) -> None:
        return None

    async def make_request(
        self, bot: Bot, method: TelegramMethod[Any], timeout: int | None = None
    ) -> Any:
        self.calls.append(method)
        if type(method) in self.fail_methods:
            raise TelegramBadRequest(method=method, message="fake failure")
        if isinstance(method, SendMessage):
            return Message(
                message_id=next(self._ids),
                date=NOW,
                chat=Chat(id=int(str(method.chat_id)), type="private"),
                text=method.text,
            ).as_(bot)
        if isinstance(method, EditMessageText):
            return Message(
                message_id=int(method.message_id or 0),
                date=NOW,
                chat=Chat(id=int(method.chat_id or 0), type="private"),
                text=method.text,
            ).as_(bot)
        if isinstance(method, AnswerCallbackQuery | SendChatAction | EditMessageReplyMarkup):
            return True
        if isinstance(method, SendDocument):
            document = method.document
            assert isinstance(document, BufferedInputFile)
            self.documents.append((document.filename or "", document.data, method.caption))
            return Message(
                message_id=next(self._ids),
                date=NOW,
                chat=Chat(id=int(str(method.chat_id)), type="private"),
                caption=method.caption,
            ).as_(bot)
        if isinstance(method, GetFile):
            if method.file_id not in self.files:
                raise TelegramBadRequest(method=method, message="file not found")
            size = self.reported_sizes.get(method.file_id, len(self.files[method.file_id]))
            return File(
                file_id=method.file_id,
                file_unique_id="u" + method.file_id,
                file_size=size,
                file_path=f"documents/{method.file_id}",
            )
        raise AssertionError(f"unexpected method {type(method).__name__}")

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        self.stream_urls.append(url)
        if self.download_hang is not None:
            await self.download_hang.wait()
        if self.download_error is not None:
            raise self.download_error
        file_id = url.rsplit("/", 1)[-1]
        data = self.files[file_id]
        for i in range(0, len(data), chunk_size):
            yield data[i : i + chunk_size]

    # ---------------------------------------------------------------- helpers

    def sent(self, kind: type) -> list[Any]:
        return [c for c in self.calls if isinstance(c, kind)]

    def texts(self) -> list[str]:
        out: list[str] = []
        for call in self.calls:
            if isinstance(call, SendMessage | EditMessageText | AnswerCallbackQuery) and call.text:
                out.append(call.text)
        return out


def network_error() -> TelegramNetworkError:
    return TelegramNetworkError(method=GetFile(file_id="x"), message="fake network failure")


_update_ids = itertools.count(1)


def user(user_id: int = 1001) -> User:
    return User(id=user_id, is_bot=False, first_name="Test")


def message_update(
    *,
    user_id: int = 1001,
    chat_type: str = "private",
    text: str | None = None,
    photo: bool = False,
    document: tuple[str, str | None, int | None, str] | None = None,  # id, mime, size, name
    sticker: bool = False,
    caption: str | None = None,
    photo_size: int | None = 1234,
) -> Update:
    fields: dict[str, Any] = {}
    if text is not None:
        fields["text"] = text
    if photo:
        fields["photo"] = [
            PhotoSize(file_id="small", file_unique_id="s", width=90, height=60, file_size=100),
            PhotoSize(
                file_id="photo1", file_unique_id="p", width=1280, height=960, file_size=photo_size
            ),
        ]
    if document is not None:
        file_id, mime, size, name = document
        fields["document"] = Document(
            file_id=file_id, file_unique_id="d" + file_id, mime_type=mime, file_size=size,
            file_name=name,
        )  # fmt: skip
    if sticker:
        fields["sticker"] = Sticker(
            file_id="st", file_unique_id="st", type="regular", width=10, height=10,
            is_animated=False, is_video=False,
        )  # fmt: skip
    if caption is not None:
        fields["caption"] = caption
    chat_id = user_id if chat_type == "private" else -100500
    return Update(
        update_id=next(_update_ids),
        message=Message(
            message_id=next(_update_ids),
            date=NOW,
            chat=Chat(id=chat_id, type=chat_type),
            from_user=user(user_id),
            **fields,
        ),
    )


def callback_update(data: str, *, user_id: int = 1001) -> Update:
    return Update(
        update_id=next(_update_ids),
        callback_query=CallbackQuery(
            id=str(next(_update_ids)),
            from_user=user(user_id),
            chat_instance="ci",
            data=data,
            message=Message(
                message_id=77, date=NOW, chat=Chat(id=user_id, type="private"), text="x"
            ),
        ),
    )
