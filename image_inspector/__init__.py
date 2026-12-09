"""Image Inspector: self-hosted Telegram image inspection bot.

The bot validates and sanitises every uploaded image in an isolated worker process,
then sends it to the DeepSeek vision API (one fixed model, no OCR, no fallback) for
Persian extraction of receipt, card and payment-screenshot details. Results are
unverified information only (docs/phases/DEEPSEEK_MIGRATION.md).
"""

__version__ = "0.1.0"
