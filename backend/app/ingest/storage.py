"""Content-addressed file store: objects/<sha[:2]>/<sha>/<filename>.

Identical bytes are stored once; the SHA-256 is the integrity check recorded on every
dataset version.
"""

import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from app.core.exceptions import ValidationAppError

CHUNK = 1024 * 1024
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename(name: str | None, default: str = "upload.bin") -> str:
    base = os.path.basename(name or "") or default
    cleaned = _SAFE_NAME.sub("_", base).strip("._") or default
    return cleaned[:150]


@dataclass(frozen=True)
class StoredObject:
    path: Path
    sha256: str
    size_bytes: int
    file_name: str


class ObjectStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        (self.root / "objects").mkdir(parents=True, exist_ok=True)  # raw inputs
        (self.root / "processed").mkdir(parents=True, exist_ok=True)  # pipeline outputs
        (self.root / "tmp").mkdir(parents=True, exist_ok=True)
        (self.root / "cache").mkdir(parents=True, exist_ok=True)
        (self.root / "work").mkdir(parents=True, exist_ok=True)

    @property
    def cache_dir(self) -> Path:
        return self.root / "cache"

    def put_stream(self, stream: BinaryIO, file_name: str, max_bytes: int,
                   area: str = "objects") -> StoredObject:
        """Copy a stream into the store, hashing as it goes and enforcing a size limit."""
        digest, size = hashlib.sha256(), 0
        fd, tmp = tempfile.mkstemp(dir=self.root / "tmp")
        try:
            with os.fdopen(fd, "wb") as out:
                while chunk := stream.read(CHUNK):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValidationAppError(
                            f"File exceeds the {max_bytes // (1024 * 1024)} MB limit")
                    digest.update(chunk)
                    out.write(chunk)
            if size == 0:
                raise ValidationAppError("File is empty")
            return self._commit(Path(tmp), digest.hexdigest(), size, safe_filename(file_name),
                                area)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def put_file(self, path: Path, file_name: str, max_bytes: int,
                 area: str = "objects") -> StoredObject:
        """area: "objects" for raw data, "processed" for derived data (kept separate)."""
        with open(path, "rb") as fh:
            return self.put_stream(fh, file_name, max_bytes, area)

    def _commit(self, tmp: Path, sha: str, size: int, name: str, area: str) -> StoredObject:
        if area not in ("objects", "processed"):
            raise ValueError(area)
        folder = self.root / area / sha[:2] / sha
        target = folder / name
        if not target.exists():
            folder.mkdir(parents=True, exist_ok=True)
            existing = next(folder.iterdir(), None)
            if existing is not None:
                target = existing  # same bytes stored earlier under another name
            else:
                shutil.move(str(tmp), target)
        return StoredObject(target, sha, size, target.name)

    def uri(self, obj: StoredObject) -> str:
        return obj.path.relative_to(self.root).as_posix()

    def resolve(self, uri: str) -> Path:
        path = (self.root / uri).resolve()
        if self.root not in path.parents:
            raise ValidationAppError("Invalid storage path")
        return path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()
