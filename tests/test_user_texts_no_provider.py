"""No provider name reaches Telegram users: the external image processor is always
called «پردازشگر تصویر» in user-facing text. Internal names (the client class, settings,
URLs, model IDs, logs, docs) are not user-facing and are not checked here."""

import ast
import re
from pathlib import Path

import pytest

from image_inspector.bot import handlers, messages_fa, vision_fa
from image_inspector.errors import ErrorCode
from image_inspector.vision.client import VisionResult

ROOT = Path(__file__).resolve().parent.parent
# Latin and Persian spellings, any case, optional space/hyphen/ZWNJ inside.
_GAP = r"[\s\-" + chr(0x200C) + "]*"  # space, hyphen or ZWNJ (never literal in source)
PROVIDER_RE = re.compile("deep" + _GAP + "seek|دیپ" + _GAP + "سیک", re.IGNORECASE)
PHRASE = "پردازشگر تصویر"
# Modules whose string literals are Telegram texts, buttons or captions.
USER_FACING_MODULES = (messages_fa, vision_fa, handlers)


def _literals(module: object) -> list[str]:
    """Every string literal in the module's source except docstrings."""
    path = Path(module.__file__)  # type: ignore[attr-defined]
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def test_pattern_matches_the_spellings() -> None:
    for name in (
        "DeepSeek",
        "deepseek-flash",
        "Deep Seek",
        "DEEP-SEEK",
        "دیپ" + chr(0x200C) + "سیک",
    ):
        assert PROVIDER_RE.search(name), name
    assert not PROVIDER_RE.search(PHRASE)


@pytest.mark.parametrize("module", USER_FACING_MODULES, ids=lambda m: m.__name__)
def test_no_provider_name_in_user_facing_string_literals(module: object) -> None:
    leaks = [s for s in _literals(module) if PROVIDER_RE.search(s)]
    assert leaks == []


def _catalog() -> list[str]:
    fa = messages_fa
    texts: list[str] = []
    for module in (fa, vision_fa):  # module constants (not dunders such as __doc__)
        texts += [v for k, v in vars(module).items() if isinstance(v, str) and k[:2] != "__"]
        texts += [
            item
            for k, v in vars(module).items()
            if isinstance(v, dict) and k[:2] != "__"
            for item in v.values()
            if isinstance(item, str)
        ]
    texts += [fa.welcome(), fa.help_text(max_mb=20, max_megapixels=40, min_side=32, per_minute=5)]
    for on in (True, False):
        texts += [fa.btn_detail(on), fa.btn_attach_txt(on), fa.btn_low_conf(on)]
    texts += [fa.user_stats(images=1, errors=1, average_ms=1, days=1)]
    texts += [fa.global_stats(images=1, errors=1, average_ms=1, days=1, users_with_settings=1)]
    texts += [fa.queued(2)]
    texts += [fa.error(code, "0123456789abcdef") for code in ErrorCode]
    for result in (VisionResult("متن"), VisionResult("متن", truncated=True),
                   VisionResult("\n".join(["سطر " * 200] * 400))):  # fmt: skip
        rendered = vision_fa.render(result, attach_txt=True)
        texts += rendered.messages
        texts += [name + data.decode("utf-8") for name, data in rendered.attachments]
    return texts


def test_no_provider_name_in_rendered_catalog() -> None:
    leaks = [t for t in _catalog() if PROVIDER_RE.search(t)]
    assert leaks == []


def test_processor_is_named_in_persian_where_users_see_it() -> None:
    assert PHRASE in messages_fa.ANALYSING
    assert PHRASE in vision_fa.TITLE
    help_text = messages_fa.help_text(max_mb=20, max_megapixels=40, min_side=32, per_minute=5)
    assert PHRASE in help_text
    assert "سرویس خارجی" in help_text  # the privacy notice still says images leave the server
    for code in (ErrorCode.VISION_AUTH, ErrorCode.VISION_BALANCE, ErrorCode.VISION_UNAVAILABLE):
        assert PHRASE in messages_fa.ERRORS[code]
