"""``python -m image_inspector``: see :mod:`image_inspector.cli`.

Kept minimal on purpose: worker processes use the ``spawn`` start method, which
re-imports the parent's main module in every worker. The ``__main__`` guard keeps that
import free of side effects; all logic lives in ``cli.py``.
"""

if __name__ == "__main__":
    import sys

    from image_inspector.cli import main

    sys.exit(main())
