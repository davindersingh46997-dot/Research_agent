from io import BytesIO
from uuid import uuid4

from backend.rag.errors import ExtractionError
from backend.rag.types import (
    Asset,
    Element,
    ExtractionWarning,
    Relationship,
    SourceLocation,
    SourceManifest,
)

from .base import ExtractionResult


class ImageExtractor:
    def extract(
        self,
        source: SourceManifest,
        document_id: str,
        ingestion_id: str,
    ) -> ExtractionResult:
        try:
            from PIL import Image, ImageOps
        except ImportError as exc:
            raise ExtractionError("Pillow is required for image extraction.") from exc

        try:
            with Image.open(source.stored_path) as image:
                image.verify()
            with Image.open(source.stored_path) as image:
                width, height = image.size
                working = ImageOps.grayscale(image)
                buffer = BytesIO()
                working.save(buffer, format="PNG")
        except Exception as exc:
            raise ExtractionError(
                f"{source.filename} is not a readable image."
            ) from exc

        asset = Asset(
            asset_id=str(uuid4()),
            asset_type="image",
            mime_type=source.mime_type,
            path=source.stored_path,
            sha256=source.sha256,
            width=width,
            height=height,
        )
        image_element = Element(
            element_id=str(uuid4()),
            type="image",
            order=1,
            source_location=SourceLocation(),
            content=None,
            asset=asset,
            metadata={"extraction_method": "pillow"},
        )
        elements = [image_element]
        relationships: list[Relationship] = []
        warnings: list[ExtractionWarning] = []

        try:
            import pytesseract

            data = pytesseract.image_to_data(
                buffer.getvalue(),
                lang="eng",
                output_type=pytesseract.Output.DICT,
            )
            text = " ".join(
                word.strip()
                for word in data.get("text", [])
                if isinstance(word, str) and word.strip()
            )
            if text:
                confidences = [
                    float(value)
                    for value in data.get("conf", [])
                    if str(value).replace(".", "", 1).isdigit()
                ]
                ocr_element = Element(
                    element_id=str(uuid4()),
                    type="ocr",
                    order=2,
                    source_location=SourceLocation(),
                    content=text,
                    asset=None,
                    metadata={
                        "extraction_method": "tesseract",
                        "confidence": (
                            sum(confidences) / len(confidences)
                            if confidences
                            else None
                        ),
                        "preprocessing": ["grayscale"],
                        "language": "eng",
                    },
                )
                elements.append(ocr_element)
                relationships.append(
                    Relationship(
                        relationship_id=str(uuid4()),
                        type="ocr_of",
                        from_element_id=ocr_element.element_id,
                        to_element_id=image_element.element_id,
                    )
                )
            else:
                warnings.append(
                    self._warning(
                        "IMAGE_OCR_EMPTY",
                        "OCR returned no text for the image.",
                    )
                )
        except ImportError:
            warnings.append(
                self._warning(
                    "OCR_UNAVAILABLE",
                    "pytesseract is unavailable; image OCR was skipped.",
                )
            )
        except Exception as exc:
            warnings.append(
                self._warning(
                    "IMAGE_OCR_FAILED",
                    f"OCR failed for the image: {type(exc).__name__}.",
                )
            )

        return ExtractionResult(
            elements=tuple(elements),
            relationships=tuple(relationships),
            warnings=tuple(warnings),
            document_metadata={"width": width, "height": height},
        )

    @staticmethod
    def _warning(code: str, message: str) -> ExtractionWarning:
        return ExtractionWarning(
            warning_id=str(uuid4()),
            code=code,
            severity="warning",
            message=message,
            source_location=SourceLocation(),
        )
