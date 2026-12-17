"""Chronos Settings: keys, agents and your profile, in a local page.

    uv run python -m core.settings            # opens it in your browser
    uv run python -m core.settings --no-browser

The first time (nothing set up yet) it walks through setup step by step; after that it
opens as Settings. `python -m core.setup` is the same page, kept for older instructions.
"""

import sys

from core.setup import run

if __name__ == "__main__":
    run(open_browser="--no-browser" not in sys.argv)
