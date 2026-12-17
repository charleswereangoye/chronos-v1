"""Check that every runtime dependency's licence fits Chronos's licensing.

Chronos is offered under the AGPL-3.0 and under a commercial licence (see NOTICE). A
dependency must allow both, so copyleft licences that would bind the whole program
(GPL, AGPL) and non-commercial ones are refused. Weak copyleft that applies only to the
library itself (LGPL, MPL) is fine, because Chronos uses those libraries unchanged.

    uv run python -m core.licences      # exit code 1 if any package fails

The runtime packages are the ones in uv.lock for every extra, without the dev tools. Each
licence is read from the installed package's own metadata, so run it after
`uv sync --all-extras`.
"""

from __future__ import annotations

import re
import subprocess
import sys
from importlib import metadata

# SPDX ids (or trove-classifier names, normalised below) that are fine for both licences
ALLOWED = {
    "MIT", "MIT-0", "MIT-CMU", "BSD-2-Clause", "BSD-3-Clause", "0BSD", "ISC", "Apache-2.0",
    "PSF-2.0", "Python-2.0", "MPL-2.0", "LGPL-2.1-only", "LGPL-2.1-or-later", "LGPL-3.0-only",
    "LGPL-3.0-or-later", "Unlicense", "CC0-1.0", "Zlib", "HPND", "BSD",
}
# Trove classifiers and free-text licence fields, mapped to an SPDX id
CLASSIFIERS = {
    "MIT License": "MIT", "BSD License": "BSD", "Apache Software License": "Apache-2.0",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0", "Python Software Foundation License": "PSF-2.0",
    "The Unlicense (Unlicense)": "Unlicense", "ISC License (ISCL)": "ISC", "Apache 2.0": "Apache-2.0",
    "GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0-only",
    "GNU Lesser General Public License v2 or later (LGPLv2+)": "LGPL-2.1-or-later",
    "Historical Permission Notice and Disclaimer (HPND)": "HPND", "Zlib/libpng License": "Zlib",
    "OSI Approved": None,  # says nothing on its own
}
# Packages whose metadata doesn't state a licence, checked by hand. Keep the reason.
REVIEWED: dict[str, tuple[str, str]] = {}  # "name": ("SPDX id", "how it was checked")


def runtime_packages() -> list[str]:
    """Names of every package Chronos needs at run time on this platform (all extras, no dev
    tools), from uv.lock. Packages for other platforms (say, Windows-only) are left out."""
    from packaging.markers import Marker

    out = subprocess.run(
        ["uv", "export", "--frozen", "--all-extras", "--no-dev", "--no-hashes", "--no-emit-project"],
        check=True, capture_output=True, text=True,
    ).stdout
    names = []
    for line in out.splitlines():
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==[^ ;]+(?:\s*;\s*(.+))?$", line.strip())
        if m and (not m.group(2) or Marker(m.group(2)).evaluate()):
            names.append(m.group(1))
    return names


def licences_of(dist: metadata.Distribution) -> set[str]:
    """The licence ids a package states: SPDX expression first, then classifiers, then the free-text field."""
    m = dist.metadata
    expression = (m.get("License-Expression") or "").strip()
    if expression:
        return {"|".join(sorted(p.strip() for p in re.split(r"\s+OR\s+", expression.strip("()"))))}
    found = set()
    for c in m.get_all("Classifier") or []:
        if c.startswith("License ::"):
            name = c.split("::")[-1].strip()
            spdx = CLASSIFIERS.get(name, name)
            if spdx:
                found.add(spdx)
    if not found:
        text = (m.get("License") or "").strip().splitlines()[0] if m.get("License") else ""
        if text:
            found.add(CLASSIFIERS.get(text, text))
    return found


def is_allowed(lic: str) -> bool:
    """True if a licence (or, for "A|B" choices and "A AND B" combinations, the right parts) is allowed."""
    if "|" in lic:  # A OR B: we may pick any allowed option
        return any(is_allowed(x) for x in lic.split("|"))
    parts = [p.strip("() ") for p in re.split(r"\s+AND\s+", lic)]
    return all(p in ALLOWED for p in parts)


def check(names: list[str] | None = None) -> list[str]:
    """Problems, one line each. Empty means every package is fine."""
    problems = []
    for name in names if names is not None else runtime_packages():
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in REVIEWED:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            problems.append(f"{name}: not installed, so its licence can't be read (run uv sync --all-extras)")
            continue
        found = licences_of(dist)
        if not found:
            problems.append(f"{name}: states no licence. Check it by hand and add it to REVIEWED with the reason.")
        elif not all(is_allowed(x) for x in found):
            problems.append(f"{name}: {', '.join(sorted(found))} is not allowed with AGPL-3.0 plus a commercial licence")
    return problems


if __name__ == "__main__":
    names = runtime_packages()
    problems = check(names)
    for p in problems:
        print(f"FAIL {p}")
    print(f"{len(names) - len(problems)} of {len(names)} runtime packages have licences that fit Chronos's licensing.")
    sys.exit(1 if problems else 0)
