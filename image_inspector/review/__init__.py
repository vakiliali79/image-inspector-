"""Pass 2: contextual correction, structured extraction and categorization (Plan §3-§6).

* :mod:`prompt` — the versioned pass-2 instructions (JSON output, internal only).
* :mod:`schema` — the tolerant parser of the pass-2 JSON into typed records.
* :mod:`validate` — deterministic checks against pass 1 that add findings and never
  change a value (Plan §4.2).
* :mod:`render` — the Persian Section 2 of the Telegram report.
"""
