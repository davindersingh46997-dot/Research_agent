import hashlib
import json
import mimetypes
import os
import re
from pathlib import Path
from uuid import uuid4

from backend.rag.errors import DocumentIngestionError
from backend.rag.types import Asset, SourceManifest


SUPPORTED_SUFFIXES = {".pdf", ".pptx", ".png", ".jpg", ".jpeg"}
_SAFE_FILENAME_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename(filename: str) -> str:
    normalized = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    normalized = _SAFE_FILENAME_PATTERN.sub("_", normalized)
    if not normalized or normalized in {".", ".."} or len(normalized) > 255:
        raise DocumentIngestionError(
            "A valid filename of at most 255 characters is required."
        )
    return normalized


def file_type_for_name(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        supported = ", ".join(sorted(SUPPORTED_SUFFIXES))
        raise DocumentIngestionError(
            f"Unsupported file type for {filename}; supported types: {supported}."
        )
    return suffix.lstrip(".")


def validate_file_signature(filename: str, content: bytes) -> None:
    suffix = Path(filename).suffix.lower()
    signatures = {
        ".pdf": (b"%PDF-",),
        ".pptx": (b"PK\x03\x04",),
        ".png": (b"\x89PNG\r\n\x1a\n",),
        ".jpg": (b"\xff\xd8\xff",),
        ".jpeg": (b"\xff\xd8\xff",),
    }
    if not content.startswith(signatures[suffix]):
        raise DocumentIngestionError(f"{filename} has an invalid {suffix} signature.")


class FileStorage:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.uploads = self.root / "uploads"
        self.assets = self.root / "assets"
        self.intermediates = self.root / "intermediates"
        self.metadata = self.root / "metadata"
        for directory in (
            self.uploads,
            self.assets,
            self.intermediates,
            self.metadata,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def prepare_source(
        self,
        filename: str,
        content: bytes,
        document_id: str,
    ) -> SourceManifest:
        safe_name = safe_filename(filename)
        file_type = file_type_for_name(safe_name)
        validate_file_signature(safe_name, content)
        suffix = Path(safe_name).suffix.lower()
        directory = self.uploads / document_id
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"source{suffix}"
        self._atomic_write(path, content)
        mime_type = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        return SourceManifest(
            filename=safe_name,
            file_type=file_type,
            mime_type=mime_type,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            stored_path=str(path.resolve()),
        )

    def save_asset(
        self,
        document_id: str,
        asset_id: str,
        content: bytes,
        mime_type: str,
        width: int | None,
        height: int | None,
    ) -> Asset:
        extension = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
        }.get(mime_type, ".bin")
        directory = self.assets / document_id
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{asset_id}{extension}"
        self._atomic_write(path, content)
        return Asset(
            asset_id=asset_id,
            asset_type="image",
            mime_type=mime_type,
            path=str(path.resolve()),
            sha256=hashlib.sha256(content).hexdigest(),
            width=width,
            height=height,
        )

    def write_json(self, path: str | Path, value: object) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
        self._atomic_write(path, serialized)

    def read_json(self, path: str | Path) -> object:
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def document_directory(self, document_id: str) -> Path:
        return self.metadata / document_id

    def delete_document(self, document_id: str) -> None:
        for directory in (
            self.uploads / document_id,
            self.assets / document_id,
            self.intermediates / document_id,
            self.metadata / document_id,
        ):
            if directory.exists():
                for path in sorted(directory.rglob("*"), reverse=True):
                    if path.is_file():
                        path.unlink()
                directory.rmdir()

    @staticmethod
    def _atomic_write(path: Path, content: bytes) -> None:
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_bytes(content)
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()
