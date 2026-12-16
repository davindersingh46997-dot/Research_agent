from dataclasses import dataclass, field
from typing import Protocol

from backend.rag.types import Element, ExtractionWarning, Relationship, SourceManifest


@dataclass(frozen=True)
class ExtractionResult:
    elements: tuple[Element, ...]
    relationships: tuple[Relationship, ...] = ()
    warnings: tuple[ExtractionWarning, ...] = ()
    document_metadata: dict[str, object] = field(default_factory=dict)


class Extractor(Protocol):
    def extract(
        self,
        source: SourceManifest,
        document_id: str,
        ingestion_id: str,
    ) -> ExtractionResult: ...
