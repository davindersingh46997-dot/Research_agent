from uuid import uuid4

from backend.rag.errors import ExtractionError
from backend.rag.storage.file_storage import FileStorage
from backend.rag.types import (
    Element,
    ExtractionWarning,
    SourceLocation,
    SourceManifest,
)

from .base import ExtractionResult


class PPTXExtractor:
    def __init__(self, file_storage: FileStorage) -> None:
        self._files = file_storage

    def extract(
        self,
        source: SourceManifest,
        document_id: str,
        ingestion_id: str,
    ) -> ExtractionResult:
        try:
            from pptx import Presentation
        except ImportError as exc:
            raise ExtractionError("python-pptx is required for PPTX extraction.") from exc

        try:
            presentation = Presentation(source.stored_path)
        except Exception as exc:
            raise ExtractionError(
                f"{source.filename} is not a readable PPTX file."
            ) from exc

        elements: list[Element] = []
        warnings: list[ExtractionWarning] = []
        order = 0
        for slide_number, slide in enumerate(presentation.slides, start=1):
            for shape_index, shape in enumerate(slide.shapes):
                location = SourceLocation(
                    slide_number=slide_number,
                    shape_id=getattr(shape, "shape_id", None),
                    bounding_box={
                        "left": int(shape.left),
                        "top": int(shape.top),
                        "width": int(shape.width),
                        "height": int(shape.height),
                        "coordinate_space": "EMU",
                    },
                )
                metadata = {
                    "shape_name": getattr(shape, "name", None),
                    "shape_type": int(getattr(shape, "shape_type", 0)),
                    "shape_index": shape_index,
                }
                if int(getattr(shape, "shape_type", 0)) == 6:
                    warnings.append(
                        self._warning(
                            "PPTX_GROUPED_CONTENT_NOT_EXTRACTED",
                            "Grouped or SmartArt content was not recursively extracted.",
                            slide_number,
                            shape_id=location.shape_id,
                        )
                    )
                if getattr(shape, "has_table", False):
                    table = shape.table
                    headers = [
                        cell.text.strip() for cell in table.rows[0].cells
                    ]
                    rows = [
                        [cell.text.strip() for cell in row.cells]
                        for row in table.rows[1:]
                    ]
                    if headers and rows:
                        order += 1
                        elements.append(
                            Element(
                                element_id=str(uuid4()),
                                type="table",
                                order=order,
                                source_location=location,
                                content={
                                    "headers": headers,
                                    "rows": rows,
                                    "header_row_index": 0,
                                    "row_count": len(rows),
                                    "column_count": len(headers),
                                },
                                asset=None,
                                metadata={**metadata, "extraction_method": "python-pptx"},
                            )
                        )
                    continue

                if getattr(shape, "has_text_frame", False):
                    text = shape.text.strip()
                    if text:
                        order += 1
                        elements.append(
                            Element(
                                element_id=str(uuid4()),
                                type="text",
                                order=order,
                                source_location=location,
                                content=text,
                                asset=None,
                                metadata={
                                    **metadata,
                                    "extraction_method": "python-pptx",
                                },
                            )
                        )

                if getattr(shape, "has_chart", False):
                    try:
                        chart = shape.chart
                        series_data = []
                        for series in chart.series:
                            series_data.append(
                                {
                                    "name": series.name,
                                    "values": [float(value) for value in series.values],
                                }
                            )
                        order += 1
                        elements.append(
                            Element(
                                element_id=str(uuid4()),
                                type="chart",
                                order=order,
                                source_location=location,
                                content={"series": series_data},
                                asset=None,
                                metadata={
                                    **metadata,
                                    "extraction_method": "python-pptx",
                                },
                            )
                        )
                    except Exception:
                        warnings.append(
                            self._warning(
                                "PPTX_CHART_EXTRACTION_FAILED",
                                f"Chart data on slide {slide_number} could not be extracted.",
                                slide_number,
                                shape_id=location.shape_id,
                            )
                        )

                try:
                    image = shape.image
                    asset = self._files.save_asset(
                        document_id,
                        str(uuid4()),
                        image.blob,
                        image.content_type,
                        None,
                        None,
                    )
                    order += 1
                    elements.append(
                        Element(
                            element_id=str(uuid4()),
                            type="image",
                            order=order,
                            source_location=location,
                            content=None,
                            asset=asset,
                            metadata={
                                **metadata,
                                "extraction_method": "python-pptx",
                            },
                        )
                    )
                except (AttributeError, KeyError, ValueError):
                    pass

        warnings.append(
            self._warning(
                "PPTX_NOTES_NOT_EXTRACTED",
                "Speaker notes are not included in the initial extraction scope.",
                None,
            )
        )
        return ExtractionResult(
            elements=tuple(elements),
            relationships=(),
            warnings=tuple(warnings),
            document_metadata={"slide_count": len(presentation.slides)},
        )

    @staticmethod
    def _warning(
        code: str,
        message: str,
        slide_number: int | None,
        *,
        shape_id: int | None = None,
    ) -> ExtractionWarning:
        return ExtractionWarning(
            warning_id=str(uuid4()),
            code=code,
            severity="warning",
            message=message,
            source_location=SourceLocation(
                slide_number=slide_number,
                shape_id=shape_id,
            ),
        )
