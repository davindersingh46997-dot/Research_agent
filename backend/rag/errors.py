class RAGError(RuntimeError):
    """Base exception for RAG failures."""


class DocumentIngestionError(ValueError):
    """Raised when an uploaded document cannot be safely indexed."""


class ExtractionError(RAGError):
    """Raised when required content extraction fails."""


class OCRError(RAGError):
    """Raised when OCR cannot complete."""


class EmbeddingModelError(RAGError):
    """Raised when local semantic embedding inference is unavailable."""


class VectorStoreError(RAGError):
    """Raised when vector storage or retrieval fails."""


class MetadataStoreError(RAGError):
    """Raised when metadata persistence fails."""
