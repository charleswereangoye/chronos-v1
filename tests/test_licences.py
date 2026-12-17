"""The dependency licence check (core/licences.py)."""

import pytest

from core import licences


@pytest.mark.parametrize("lic, ok", [
    ("MIT", True), ("Apache-2.0", True), ("BSD-3-Clause AND 0BSD AND MIT", True),
    ("LGPL-3.0-only", True), ("MPL-2.0", True),
    ("Apache-2.0|BSD-3-Clause", True),          # either: one is enough
    ("GPL-3.0-only", False), ("AGPL-3.0-only", False),  # would rule out the commercial licence
    ("GPL-3.0-only|MIT", True),                 # dual: we take MIT
    ("MIT AND GPL-2.0-only", False),            # both apply: GPL part fails
    ("CC-BY-NC-4.0", False), ("Proprietary", False),
])
def test_licence_rules(lic, ok):
    assert licences.is_allowed(lic) is ok


class FakeDist:
    def __init__(self, fields, classifiers=()):
        self._fields, self._classifiers = fields, list(classifiers)

    @property
    def metadata(self):
        outer = self

        class M:
            def get(self, key, default=None):
                return outer._fields.get(key, default)

            def get_all(self, key):
                return outer._classifiers if key == "Classifier" else None

        return M()


def test_licence_is_read_from_expression_then_classifiers_then_text():
    assert licences.licences_of(FakeDist({"License-Expression": "Apache-2.0 OR BSD-3-Clause"})) == {"Apache-2.0|BSD-3-Clause"}
    assert licences.licences_of(FakeDist({}, ["License :: OSI Approved :: MIT License"])) == {"MIT"}
    assert licences.licences_of(FakeDist({"License": "Apache 2.0"})) == {"Apache-2.0"}
    assert licences.licences_of(FakeDist({})) == set()


def test_check_reports_bad_and_unknown_packages(monkeypatch):
    dists = {"good": FakeDist({"License-Expression": "MIT"}), "gpl": FakeDist({"License-Expression": "GPL-3.0-only"}),
             "silent": FakeDist({})}

    def fake(name):
        if name not in dists:
            raise licences.metadata.PackageNotFoundError(name)
        return dists[name]

    monkeypatch.setattr(licences.metadata, "distribution", fake)
    problems = licences.check(["good", "gpl", "silent", "missing"])
    assert len(problems) == 3
    assert any(p.startswith("gpl: GPL-3.0-only") for p in problems)
    assert any(p.startswith("silent: states no licence") for p in problems)
    assert any(p.startswith("missing: not installed") for p in problems)
