from uuid import uuid4

from backend.rag.errors import ExtractionError
from backend.rag.storage.file_storage import FileStorage
from backend.rag.types import (
    Element,
    ExtractionWarning,
    Relationship,
    SourceLocation,
    SourceManifest,
)

from .base import ExtractionResult


class PDFExtractor:
    def __init__(
        self,
        file_storage: FileStorage,
        *,
        ocr_min_characters: int = 80,
    ) -> None:
        self._files = file_storage
        self._ocr_min_characters = ocr_min_characters

    def extract(
        self,
        source: SourceManifest,
        document_id: str,
        ingestion_id: str,
    ) -> ExtractionResult:
        try:
            import fitz
        except ImportError as exc:
            raise ExtractionError("PyMuPDF is required for PDF extraction.") from exc

        elements: list[Element] = []
        relationships: list[Relationship] = []
        warnings: list[ExtractionWarning] = []
        try:
            document = fitz.open(source.stored_path)
        except Exception as exc:
            raise ExtractionError(f"{source.filename} is not a readable PDF.") from exc

        try:
            page_count = document.page_count
            order = 0
            for page_number in range(1, page_count + 1):
                page = document.load_page(page_number - 1)
                page_text = page.get_text("text").strip()
                text_blocks = page.get_text("dict").get("blocks", [])
                for block in text_blocks:
                    if block.get("type") != 0:
                        continue

                    lines = block.get("lines",[])
                    for line in lines:
                        spans = line.get("spans",[])

                        for span in spans:
                            text = span.get("text", "").strip()
                            if not text:
                                continue
                            order += 1
                            elements.append(
                                Element(
                                    element_id=str(uuid4()),
                                    type="text",
                                    order=order,
                                    source_location=SourceLocation(
                                        page_number=page_number,
                                        bounding_box={
                                            "x0": float(span.get("bbox", [0, 0, 0, 0])[0]),
                                            "y0": float(span.get("bbox", [0, 0, 0, 0])[1]),
                                            "x1": float(span.get("bbox", [0, 0, 0, 0])[2]),
                                            "y1": float(span.get("bbox", [0, 0, 0, 0])[3]),
                                            "coordinate_space": "page-points",
                                        },
                                    ),
                                    content=text,
                                    asset=None,
                                    metadata={"extraction_method": "pymupdf"},
                                )
                            )

        
                if len(page_text) < self._ocr_min_characters:
                    (
                        ocr_element,
                        ocr_image_element,
                        ocr_relationship,
                        warning,
                    ) = self._ocr_page(
                        document_id,
                        page_number,
                        page,
                        order,
                    )
                    if ocr_image_element:
                        order += 1
                        elements.append(ocr_image_element)
                    if ocr_element:
                        order += 1
                        elements.append(ocr_element)
                        relationships.append(ocr_relationship)
                    if warning:
                        warnings.append(warning)

                for image_index, image_info in enumerate(page.get_images(full=True)):
                    try:
                        extracted = document.extract_image(image_info[0])
                        asset = self._files.save_asset(
                            document_id,
                            str(uuid4()),
                            extracted["image"],
                            extracted.get("ext")
                            and f"image/{extracted['ext'].replace('jpg', 'jpeg')}",
                            extracted.get("width"),
                            extracted.get("height"),
                        )
                    except Exception as exc:
                        warnings.append(
                            self._warning(
                                "PDF_IMAGE_EXTRACTION_FAILED",
                                f"Embedded image {image_index + 1} on page "
                                f"{page_number} could not be extracted.",
                                page_number,
                            )
                        )
                        continue
                    order += 1
                    elements.append(
                        Element(
                            element_id=str(uuid4()),
                            type="image",
                            order=order,
                            source_location=SourceLocation(page_number=page_number),
                            content=None,
                            asset=asset,
                            metadata={
                                "extraction_method": "pymupdf",
                                "image_index": image_index,
                            },
                        )
                    )

            table_elements, table_warnings = self._extract_tables(
                document_id,
                source.stored_path,
                order,
            )
            elements.extend(table_elements)
            warnings.extend(table_warnings)
        finally:
            document.close()

        if not elements:
            warnings.append(
                self._warning(
                    "PDF_NO_EXTRACTABLE_CONTENT",
                    "No text, table, image, or OCR content was extracted.",
                    None,
                )
            )
        return ExtractionResult(
            elements=tuple(elements),
            relationships=tuple(relationships),
            warnings=tuple(warnings),
            document_metadata={
                "page_count": page_count,
                "ocr_min_characters": self._ocr_min_characters,
            },
        )

    def _ocr_page(
        self,
        document_id: str,
        page_number: int,
        page: object,
        order: int,
    ) -> tuple[
        Element | None,
        Element | None,
        Relationship | None,
        ExtractionWarning | None,
    ]:
        try:
            import pytesseract
        except ImportError:
            return (
                None,
                None,
                None,
                self._warning(
                    "OCR_UNAVAILABLE",
                    "pytesseract is unavailable for scanned PDF OCR.",
                    page_number,
                ),
            )

        try:
            pixmap = page.get_pixmap(dpi=150)
            image_bytes = pixmap.tobytes("png")
            asset = self._files.save_asset(
                document_id,
                str(uuid4()),
                image_bytes,
                "image/png",
                pixmap.width,
                pixmap.height,
            )
            data = pytesseract.image_to_data(
                image_bytes,
                lang="eng",
                output_type=pytesseract.Output.DICT,
            )
            text = " ".join(
                word.strip()
                for word in data.get("text", [])
                if isinstance(word, str) and word.strip()
            )
            confidences = [
                float(value)
                for value in data.get("conf", [])
                if str(value).replace(".", "", 1).isdigit()
            ]
            confidence = (
                sum(confidences) / len(confidences) if confidences else None
            )
            if not text:
                return (
                    None,
                    None,
                    None,
                    self._warning(
                        "PDF_OCR_EMPTY",
                        f"OCR returned no text for page {page_number}.",
                        page_number,
                    ),
                )
            image_element = Element(
                element_id=str(uuid4()),
                type="image",
                order=order + 1,
                source_location=SourceLocation(page_number=page_number),
                content=None,
                asset=asset,
                metadata={
                    "extraction_method": "pymupdf",
                    "purpose": "ocr_source",
                },
            )
            ocr_element = Element(
                element_id=str(uuid4()),
                type="ocr",
                order=order + 2,
                source_location=SourceLocation(page_number=page_number),
                content=text,
                asset=None,
                metadata={
                    "extraction_method": "tesseract",
                    "confidence": confidence,
                    "language": "eng",
                },
            )
            relationship = Relationship(
                relationship_id=str(uuid4()),
                type="ocr_of",
                from_element_id=ocr_element.element_id,
                to_element_id=image_element.element_id,
            )
            return ocr_element, image_element, relationship, None
        except Exception as exc:
            return (
                None,
                None,
                None,
                self._warning(
                    "PDF_OCR_FAILED",
                    f"OCR failed for page {page_number}: {type(exc).__name__}.",
                    page_number,
                ),
            )

    def _extract_tables(
        self,
        document_id: str,
        source_path: str,
        order: int,
    ) -> tuple[list[Element], list[ExtractionWarning]]:
        try:
            import pdfplumber
        except ImportError:
            return [], [
                self._warning(
                    "PDF_TABLE_EXTRACTOR_UNAVAILABLE",
                    "pdfplumber is unavailable; PDF tables were not extracted.",
                    None,
                )
            ]

        elements: list[Element] = []
        warnings: list[ExtractionWarning] = []
        try:
            with pdfplumber.open(source_path) as document:
                table_index = 0
                for page_number, page in enumerate(document.pages, start=1):
                    try:
                        tables = page.extract_tables()
                    except Exception:
                        warnings.append(
                            self._warning(
                                "PDF_TABLE_EXTRACTION_FAILED",
                                f"Table extraction failed on page {page_number}.",
                                page_number,
                            )
                        )
                        continue
                    for table in tables:
                        if not table or len(table) < 2:
                            continue
                        headers = [
                            str(value or "").strip()
                            for value in table[0]
                        ]
                        if not any(headers):
                            continue
                        headers = [
                            value or f"column_{index + 1}"
                            for index, value in enumerate(headers)
                        ]
                        rows = [
                            [
                                str(value or "").strip()
                                for value in row[: len(headers)]
                            ]
                            for row in table[1:]
                            if any(value not in (None, "") for value in row)
                        ]
                        if not rows:
                            continue
                        order += 1
                        elements.append(
                            Element(
                                element_id=str(uuid4()),
                                type="table",
                                order=order,
                                source_location=SourceLocation(
                                    page_number=page_number
                                ),
                                content={
                                    "headers": headers,
                                    "rows": rows,
                                    "header_row_index": 0,
                                    "row_count": len(rows),
                                    "column_count": len(headers),
                                },
                                asset=None,
                                metadata={
                                    "extraction_method": "pdfplumber",
                                    "table_index": table_index,
                                },
                            )
                        )
                        table_index += 1
        except Exception as exc:
            warnings.append(
                self._warning(
                    "PDF_TABLE_DOCUMENT_FAILED",
                    f"PDF table extraction failed: {type(exc).__name__}.",
                    None,
                )
            )
        return elements, warnings

    @staticmethod
    def _warning(
        code: str,
        message: str,
        page_number: int | None,
    ) -> ExtractionWarning:
        return ExtractionWarning(
            warning_id=str(uuid4()),
            code=code,
            severity="warning",
            message=message,
            source_location=SourceLocation(page_number=page_number),
        )
