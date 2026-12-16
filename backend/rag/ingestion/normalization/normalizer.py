from backend.rag.errors import ExtractionError
from backend.rag.ingestion.extractors.base import ExtractionResult
from backend.rag.types import IRDocument, SourceManifest


IR_SCHEMA_VERSION = "rag_ir_v1"


class Normalizer:
    def normalize(
        self,
        source: SourceManifest,
        document_id: str,
        ingestion_id: str,
        extraction: ExtractionResult,
    ) -> IRDocument:
        if not extraction.elements:
            raise ExtractionError(
                f"No extractable content was found in {source.filename}."
            )

        element_ids = {element.element_id for element in extraction.elements}
        for relationship in extraction.relationships:
            if (
                relationship.from_element_id not in element_ids
                or relationship.to_element_id not in element_ids
            ):
                raise ExtractionError(
                    "An extracted relationship refers to an unknown element."
                )

        for element in extraction.elements:
            if element.type not in {
                "text",
                "table",
                "image",
                "ocr",
                "chart",
                "unsupported",
            }:
                raise ExtractionError(
                    f"Unsupported IR element type: {element.type}."
                )
            if element.type == "image" and element.asset is None:
                raise ExtractionError(
                    "An image element must contain an asset reference."
                )

        return IRDocument(
            schema_version=IR_SCHEMA_VERSION,
            document_id=document_id,
            ingestion_id=ingestion_id,
            source=source,
            document_metadata=extraction.document_metadata,
            elements=tuple(sorted(extraction.elements, key=lambda item: item.order)),
            relationships=extraction.relationships,
            warnings=extraction.warnings,
        )
