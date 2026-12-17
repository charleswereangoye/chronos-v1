"""Local model files: registry, verified download, and lookup.

Models are listed in config/models.toml with their source, pinned revision,
license and file checksums. Files go to $CHRONOS_DATA_DIR/models/<name>/<revision>/.

Chronos does not download models by itself unless CHRONOS_AUTO_DOWNLOAD_MODELS
is true; otherwise run ``uv run python -m core.models download <name>``.
Without a model, each feature falls back to its simpler built-in behaviour.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
import tempfile
import tomllib
from functools import cache
from pathlib import Path

import httpx
from pydantic import BaseModel, Field

from core.db import data_dir

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = ROOT / "config" / "models.toml"
# Permissive licenses only. Chronos is offered under AGPL-3.0 and under a commercial
# licence (see COMMERCIAL.md); a GPL/AGPL or non-commercial model would rule out the
# commercial one, so those stay out of the registry. Users can still plug them in themselves.
ALLOWED_LICENSES = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause"}


class ModelFile(BaseModel):
    path: str
    save_as: str
    size: int
    sha256: str | None = None
    git_sha1: str | None = None  # for small files stored in git rather than LFS


class ModelSpec(BaseModel):
    name: str
    task: str
    license: str
    source: str
    revision: str
    threshold: float | None = None
    files: list[ModelFile] = Field(default_factory=list)

    @property
    def download_size(self) -> int:
        return sum(f.size for f in self.files)


@cache
def registry() -> dict[str, ModelSpec]:
    with REGISTRY_PATH.open("rb") as f:
        data = tomllib.load(f)
    return {m["name"]: ModelSpec(**m) for m in data.get("model", [])}


def spec(name: str) -> ModelSpec:
    try:
        return registry()[name]
    except KeyError:
        raise KeyError(f"Unknown model {name!r}; see config/models.toml") from None


def model_dir(name: str) -> Path:
    s = spec(name)
    return data_dir() / "models" / s.name / s.revision


def _verify(data: bytes, f: ModelFile) -> bool:
    if len(data) != f.size:
        return False
    if f.sha256:
        return hashlib.sha256(data).hexdigest() == f.sha256
    if f.git_sha1:
        return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == f.git_sha1
    return False  # every file must be pinned


def is_downloaded(name: str) -> bool:
    folder = model_dir(name)
    return all((folder / f.save_as).is_file() for f in spec(name).files)


def download(name: str, client: httpx.Client | None = None) -> Path:
    """Download and verify every file of a model. Raises on any mismatch; leaves no partial files."""
    s = spec(name)
    folder = model_dir(name)
    folder.mkdir(parents=True, exist_ok=True)
    own_client = client is None
    client = client or httpx.Client(timeout=60, follow_redirects=True)
    try:
        for f in s.files:
            target = folder / f.save_as
            if target.is_file():
                continue
            url = f"{s.source}/resolve/{s.revision}/{f.path}"
            logger.info("Downloading %s (%.1f MB)", url, f.size / 1_048_576)
            resp = client.get(url)
            resp.raise_for_status()
            if not _verify(resp.content, f):
                raise ValueError(f"Checksum mismatch for {s.name}/{f.path}; refusing to use it")
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
                tmp.write(resp.content)
            os.replace(tmp.name, target)
    finally:
        if own_client:
            client.close()
    return folder


def ensure(name: str) -> Path | None:
    """The model's folder if its files are present (downloading only if auto-download is on)."""
    if is_downloaded(name):
        return model_dir(name)
    if os.getenv("CHRONOS_AUTO_DOWNLOAD_MODELS", "").lower() in ("1", "true", "yes"):
        try:
            return download(name)
        except Exception as e:
            logger.warning("Could not download model %s: %s", name, e)
    return None


def main(argv: list[str]) -> int:
    if len(argv) == 1 and argv[0] == "list":
        for s in registry().values():
            state = "downloaded" if is_downloaded(s.name) else f"not downloaded ({s.download_size / 1_048_576:.1f} MB)"
            print(f"{s.name}: {state}, {s.license}\n  {s.task}")
        return 0
    if len(argv) == 2 and argv[0] == "download":
        s = spec(argv[1])
        print(f"Downloading {s.name} ({s.download_size / 1_048_576:.1f} MB, {s.license}) from {s.source}")
        print(f"Saved to {download(s.name)}")
        return 0
    print("Usage: python -m core.models list | download <name>")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
