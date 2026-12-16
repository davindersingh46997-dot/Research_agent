from collections import defaultdict
from uuid import NAMESPACE_URL, uuid5

from backend.rag.types import Chunk, IRDocument


class Chunker:
    def __init__(
        self,
        *,
        text_target_words: int = 400,
        text_overlap_words: int = 60,
    ) -> None:
        if text_overlap_words >= text_target_words:
            raise ValueError("Chunk overlap must be smaller than the target size.")
        self._target_words = text_target_words
        self._overlap_words = text_overlap_words

    def chunk(self, document: IRDocument) -> list[Chunk]:
        chunks: list[Chunk] = []
        text_groups: dict[tuple[int | None, int | None], list[object]] = (
            defaultdict(list)
        )
        image_elements = []

        for element in document.elements:
            location = element.source_location
            if element.type in {"text", "ocr"} and isinstance(element.content, str):
                key = (location.page_number, location.slide_number)
                text_groups[key].append(element)
            elif element.type == "table":
                chunks.append(self._table_chunk(document.document_id, element))
            elif element.type == "image":
                image_elements.append(element)

        for (page_number, slide_number), elements in sorted(
            text_groups.items(),
            key=lambda item: (item[0][0] or 0, item[0][1] or 0),
        ):
            combined = "\n".join(
                str(element.content).strip()
                for element in elements
                if isinstance(element.content, str)
            )
            if not combined:
                continue
            element_ids = tuple(element.element_id for element in elements)
            section = next(
                (
                    str(element.metadata.get("section"))
                    for element in elements
                    if element.metadata.get("section")
                ),
                None,
            )
            source_location = elements[0].source_location
            for text in self._split_text(combined):
                chunks.append(
                    self._make_chunk(
                        document_id=document.document_id,
                        modality="text",
                        content=text,
                        element_ids=element_ids,
                        page_number=page_number,
                        slide_number=slide_number,
                        section=section,
                        asset_path=None,
                        source_location=source_location,
                        metadata={"kind": "text"},
                    )
                )

        for image_element in image_elements:
            location = image_element.source_location
            related = [
                relationship.from_element_id
                for relationship in document.relationships
                if relationship.to_element_id == image_element.element_id
            ]
            chunks.append(
                self._make_chunk(
                    document_id=document.document_id,
                    modality="image",
                    content=None,
                    element_ids=(image_element.element_id, *related),
                    page_number=location.page_number,
                    slide_number=location.slide_number,
                    section=None,
                    asset_path=image_element.asset.path if image_element.asset else None,
                    source_location=location,
                    metadata={"kind": "image"},
                )
            )

        return [
            Chunk(
                chunk_id=chunk.chunk_id,
                document_id=chunk.document_id,
                chunk_index=index,
                modality=chunk.modality,
                content=chunk.content,
                element_ids=chunk.element_ids,
                page_number=chunk.page_number,
                slide_number=chunk.slide_number,
                section=chunk.section,
                asset_path=chunk.asset_path,
                source_location=chunk.source_location,
                metadata=chunk.metadata,
            )
            for index, chunk in enumerate(chunks)
        ]

    def _table_chunk(self, document_id: str, element: object) -> Chunk:
        content = element.content
        if not isinstance(content, dict):
            raise ValueError("A table element must contain structured content.")
        headers = content.get("headers", [])
        rows = content.get("rows", [])
        lines = [f"Table. Headers: {' | '.join(str(item) for item in headers)}."]
        for row_index, row in enumerate(rows, start=1):
            pairs = [
                f"{header}={value}"
                for header, value in zip(headers, row)
            ]
            lines.append(f"Row {row_index}: {'; '.join(pairs)}.")
        return self._make_chunk(
            document_id=document_id,
            modality="table",
            content="\n".join(lines),
            element_ids=(element.element_id,),
            page_number=element.source_location.page_number,
            slide_number=element.source_location.slide_number,
            section=str(element.metadata.get("section"))
            if element.metadata.get("section")
            else None,
            asset_path=None,
            source_location=element.source_location,
            metadata={
                "kind": "table",
                "table_index": element.metadata.get("table_index"),
            },
        )

    def _split_text(self, text: str) -> list[str]:
        words = text.split()
        if not words:
            return []
        stride = self._target_words - self._overlap_words
        chunks = []
        for start in range(0, len(words), stride):
            chunk = " ".join(words[start : start + self._target_words]).strip()
            if chunk:
                chunks.append(chunk)
            if start + self._target_words >= len(words):
                break
        return chunks

    @staticmethod
    def _make_chunk(
        *,
        document_id: str,
        modality: str,
        content: str | None,
        element_ids: tuple[str, ...],
        page_number: int | None,
        slide_number: int | None,
        section: str | None,
        asset_path: str | None,
        source_location: object,
        metadata: dict[str, object],
    ) -> Chunk:
        identity = "|".join(
            (
                document_id,
                modality,
                str(page_number),
                str(slide_number),
                *element_ids,
                content or "",
            )
        )
        return Chunk(
            chunk_id=str(uuid5(NAMESPACE_URL, identity)),
            document_id=document_id,
            chunk_index=0,
            modality=modality,
            content=content,
            element_ids=element_ids,
            page_number=page_number,
            slide_number=slide_number,
            section=section,
            asset_path=asset_path,
            source_location=source_location,
            metadata=metadata,
        )
