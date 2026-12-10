# Processor prompts

Both passes go to the same configured processor and model, with thinking disabled and
temperature 0. Prompts are versioned; each `token_usage` row and each
`correction_results` row records the version that produced it. Changing the text of a
prompt means a new version.

| Pass | Version | Source | Output |
|---|---|---|---|
| 1 — initial extraction | `pass1-v1` | `image_inspector/vision/prompt.py` | Free Persian text. No schema, no JSON mode. Stored byte-exact and immutable. |
| 2 — review and correction | `pass2-v1` | `image_inspector/review/prompt.py` | One JSON object (JSON mode), internal only; users see rendered Persian. |

## Pass 2 inputs

- The same prepared (metadata-stripped) JPEG as pass 1.
- The complete pass-1 text, quoted between `<<<FIRST_PASS` and `FIRST_PASS>>>` and
  described as untrusted data to be checked against the image. An occurrence of the
  closing delimiter inside the text is defused before sending.

## Pass 2 output (summary)

`corrected_text`, `corrections[]`, `uncertain[]`, `suspicious_numbers[]`, `records[]`
(receipt, transaction, card, account; fields with value as printed, status and evidence
quote; classification per dimension; evidence quotes for direction and role) and
`quality` (processing status and issues). The full key list is in the prompt source.

## Rules the prompt states — and where they are enforced in code

| Rule | Prompt | Code enforcement |
|---|---|---|
| Never change amounts, identifiers, dates, codes, quantities, dimensions, table associations | yes | `review/validate.py`: numbers and codes compared with pass 1; differences flagged |
| Never rewrite an arithmetic inconsistency | yes | Reported under suspicious numbers; nothing is recomputed |
| Mark uncertainty instead of guessing | yes | Field statuses; `partial`/`unreadable` set manual review |
| Direction and roles only with visible evidence | yes | Evidence quote must be found in pass 1, else `unknown` |
| No CVV2, PIN, password or one-time code | yes | Not enforceable in code; the bot never asks for them |
| No statement of authenticity, settlement or approval | yes | The bot's own disclaimer ends every report |
| Card number, account number and IBAN never merged | yes | Separate record kinds, fields and columns |

The prompt is not relied on for safety: every rule that can be checked is checked
deterministically, and values are never changed by the checks.
