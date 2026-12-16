# Lightweight Multimodal RAG Implementation

## 1. Project Overview and Goals

This document defines a production-oriented, modular, local-first Retrieval-Augmented Generation (RAG) system for PDF documents, PowerPoint presentations (`.pptx`), and standalone images (`.png`, `.jpg`, `.jpeg`). It is intentionally limited to the initial ingestion scope:

- PDF files.
- PowerPoint presentations.
- Standalone images.
- Text-only retrieval over extracted document text and OCR text.
- Text-to-image retrieval over actual image content.

Video ingestion is explicitly out of scope. Hybrid retrieval, BM25, reranking, reciprocal-rank fusion, multi-query retrieval, advanced filtering, and retrieval fusion are not part of the initial implementation.

The system should:

- Preserve original files and extracted binary assets.
- Preserve document structure, source locations, element relationships, metadata, tables, and image references.
- Keep extraction independent from embedding and vector storage.
- Use CPU-friendly, open-source components.
- Process files sequentially or in small batches.
- Use local embedded Qdrant initially.
- Use separate text and image embedding spaces.
- Support safe retries and partial ingestion.
- Integrate with the existing FastAPI application without duplicating its API or observability infrastructure.

The target development environment has an Intel Core i5 7th-generation CPU, 8 GB RAM, no dedicated GPU, and Windows. The architecture therefore favors bounded memory use, selective OCR, model reuse, and small batches.

## 2. Architecture Overview

The implementation is divided into seven loosely coupled stages:

1. **Upload and validation**: validate an upload, enforce limits, and preserve the original file.
2. **Modality-specific extraction**: extract text, tables, images, and available structure from one supported format.
3. **Unified normalization**: convert extractor output into one versioned, JSON-compatible intermediate representation (IR).
4. **Content-aware chunking**: create searchable text chunks and table/image associations without losing provenance.
5. **Embedding generation**: generate separate BGE text vectors and CLIP image vectors.
6. **Vector storage**: upsert points and payload metadata into local embedded Qdrant.
7. **Basic retrieval**: perform separate top-k text and text-to-image searches.

Each stage has a small interface and communicates through data objects or serialized JSON. Extractors do not import embedding or Qdrant code. Chunking does not know how vectors are generated. Retrieval consumes stable metadata and does not depend on a particular extractor implementation.

All new multimodal RAG modules belong under `backend/rag/`. Existing `backend/api/rag.py` remains the HTTP boundary, while `backend/services/rag.py` becomes a compatibility adapter or a thin orchestrator over the new package. This keeps the feature isolated and avoids placing the new pipeline in unrelated service modules.

### 2.1 Architecture and Data Flow

```mermaid
flowchart LR
    U[User upload] --> V[Upload validation]
    V --> FS[Filesystem: original file]
    V --> E{File modality}

    E -->|PDF| PDF[PDF extractor]
    E -->|PPTX| PPTX[PPTX extractor]
    E -->|Image| IMG[Image extractor]

    PDF --> IR[Unified IR]
    PPTX --> IR
    IMG --> IR

    IR --> META[Metadata storage]
    IR --> CH[Content-aware chunking]
    CH --> TE[BGE text embedder]
    CH --> IE[CLIP image embedder]

    TE --> Q[(Qdrant named vectors)]
    IE --> Q
    CH --> Q
    META --> Q

    Q --> TR[Text retrieval]
    Q --> IRR[Image retrieval]
    TR --> API[FastAPI RAG API]
    IRR --> API
    API --> A[Grounded answer generation]

    FS -. asset and source references .-> IR
    META -. PostgreSQL or JSON fallback .-> IR
```

The original file and extracted assets remain on the filesystem. PostgreSQL or the JSON fallback stores structured metadata and ingestion state. Qdrant stores vectors and payload metadata, never large binary files.

## 3. Existing Repository Compatibility

The current repository contains:

- `backend/main.py`, which mounts `backend/api/rag.py`.
- `backend/api/rag.py`, which exposes document upload, document listing/deletion, table querying, and grounded RAG queries.
- `backend/services/rag.py`, which currently performs extraction, fixed-size chunking, FastEmbed BGE inference, SQLite persistence, SQLite FTS5 lexical search, and reciprocal-rank fusion.
- `backend/core/config.py`, which loads application settings from the repository-root `.env`.
- `backend/core/database.py`, which provides optional SQLAlchemy/PostgreSQL sessions and initializes ORM models when `DATABASE_URL` is configured.
- `backend/models/chat_history.py`, which stores chat history and document-source payloads in PostgreSQL when configured.
- `backend/requirements.txt`, which already includes FastEmbed, Hugging Face Hub, SQLAlchemy, PostgreSQL support, PyPDF, python-docx, and Camelot.
- `backend/tests/test_rag.py`, which uses fake embedding models and mocked extraction for deterministic tests.
- A local SQLite RAG index under `.cache/rag/index.sqlite3`.
- A local embedding cache under `.cache/rag/embedding_models`.

The existing RAG implementation is not compatible with the requested architecture because it stores vectors in SQLite, uses a single text-only pipeline, and performs hybrid lexical-semantic retrieval. The new implementation should replace that behavior in place rather than maintain a second public RAG implementation.

The existing endpoint paths and useful response fields should remain stable where practical:

- `POST /api/rag/documents`
- `GET /api/rag/documents`
- `DELETE /api/rag/documents/{document_id}`
- `POST /api/rag/query`
- `POST /api/rag/tables/query`

The response schema may gain optional multimodal fields, but existing clients should continue to receive `document_id`, `filename`, `file_type`, `size_bytes`, `chunk_count`, `created_at`, source IDs, page references, text, and retrieval scores.

The repository has uncommitted changes in RAG-related files. The implementation must inspect and preserve those changes before editing. No assumptions should be made about a clean baseline.

## 4. Component Responsibilities

### 4.1 Upload and Validation

**What it does**

- Accepts multipart uploads.
- Validates filename safety, extension, MIME hint, file signature, file size, upload count, and total upload size.
- Creates a document ID and ingestion attempt ID.
- Persists the original file before extraction.
- Records initial ingestion metadata.

**Why it is needed**

It prevents unsafe paths, unsupported formats, oversized uploads, and malformed files from entering extraction.

**Receives**

- `UploadFile` values from `backend/api/rag.py`.
- Configurable limits.

**Produces**

- A persisted source file.
- A source manifest containing document ID, filename, file type, size, hash, and ingestion attempt.
- A validation result or explicit rejection.

**Consumed by**

- The ingestion pipeline and modality-specific extractors.

### 4.2 PDF Extractor

**What it does**

- Opens PDFs page by page.
- Extracts native text with PyMuPDF.
- Captures page number and available bounding boxes.
- Detects and extracts embedded images.
- Uses pdfplumber selectively for table extraction.
- Uses Tesseract through pytesseract only for pages with insufficient native text or a detected scanned/image-based page.
- Records native-text/OCR provenance and extraction warnings.

**Why it is needed**

It preserves PDF structure and source locations without applying OCR to every page.

**Receives**

- A validated source-file path.
- Document ID and extraction configuration.

**Produces**

- Ordered text, table, image, and OCR elements in extractor-native records.
- Asset records for extracted images.
- Extraction warnings and page-level method metadata.

**Consumed by**

- The normalizer.

### 4.3 PPTX Extractor

**What it does**

- Reads a presentation slide by slide.
- Extracts shape text in shape order.
- Preserves slide numbers and useful shape metadata.
- Extracts tables with row and column structure.
- Extracts embedded images as separate assets.
- Extracts chart data where `python-pptx` exposes it reliably.
- Records limitations for speaker notes, SmartArt, unsupported embedded objects, and complex chart structures.

**Why it is needed**

It preserves presentation structure and prevents unsupported content from disappearing silently.

**Receives**

- A validated PPTX source-file path.
- Document ID and extraction configuration.

**Produces**

- Ordered slide text, table, image, chart, and warning records.
- Asset records for embedded images.

**Consumed by**

- The normalizer.

### 4.4 Standalone Image Extractor

**What it does**

- Uses Pillow to open and validate the original image.
- Preserves the original image unchanged.
- Generates a model-sized working copy only for OCR/preprocessing.
- Uses Tesseract OCR when text is available.
- Records OCR confidence and preprocessing metadata.
- Keeps OCR text linked to the image asset.

**Why it is needed**

It makes image text searchable while preserving the actual image for CLIP embeddings.

**Receives**

- A validated image source-file path.
- Document ID and extraction configuration.

**Produces**

- An image element.
- An optional OCR text element.
- Asset metadata.
- Extraction warnings.

**Consumed by**

- The normalizer.

### 4.5 Normalizer

**What it does**

- Converts extractor-specific records into the unified IR.
- Assigns stable element IDs.
- Adds document, page, slide, position, asset, relationship, and warning metadata.
- Validates the IR against the schema.
- Writes a versioned JSON document.

**Why it is needed**

It prevents downstream code from depending on PDF, PPTX, or image extractor details.

**Receives**

- Extractor-native records and asset manifests.

**Produces**

- A validated `rag_ir_v1` JSON document.

**Consumed by**

- Chunking and metadata storage.

### 4.6 Chunker

**What it does**

- Creates text chunks with page/slide and section context.
- Converts tables to deterministic searchable text while retaining structured table data.
- Associates image references with nearby text or the source element.
- Creates stable chunk IDs and chunk indexes.
- Preserves document and element provenance.

**Why it is needed**

It produces retrieval units that are meaningful and traceable rather than arbitrary text fragments.

**Receives**

- Validated IR.
- Chunking configuration.

**Produces**

- Text chunks.
- Table chunks.
- Image-associated chunks.
- Chunk-to-element relationships.

**Consumed by**

- Text embedding, image embedding, metadata storage, and Qdrant storage.

### 4.7 Text Embedder

**What it does**

- Loads `BAAI/bge-small-en-v1.5` once and reuses it.
- Generates 384-dimensional vectors for document text and query text.
- Uses CPU inference and small batches.
- Validates vector dimensions and finite values.

**Why it is needed**

It provides the only text-vector space used by text retrieval.

**Receives**

- Text chunk content and queries.

**Produces**

- 384-dimensional float vectors.
- Model name and version metadata.

**Consumed by**

- Qdrant storage and text retrieval.

### 4.8 Image Embedder

**What it does**

- Loads CLIP ViT-B/32 with `laion2b_s34b_b79k` once.
- Preprocesses image assets without changing originals.
- Generates 512-dimensional vectors for images.
- Uses the compatible CLIP text encoder for text-to-image queries.
- Processes images sequentially or in small batches.

**Why it is needed**

It enables semantic retrieval of actual image content rather than relying only on OCR.

**Receives**

- Image asset paths and text queries.

**Produces**

- 512-dimensional image vectors.
- Query vectors from the CLIP text encoder.
- Model name and version metadata.

**Consumed by**

- Qdrant storage and image retrieval.

### 4.9 Metadata Storage

**What it does**

- Stores document, element, chunk, asset, ingestion attempt, and warning metadata.
- Uses PostgreSQL when `DATABASE_URL` is configured.
- Uses a filesystem JSON store when PostgreSQL is unavailable.
- Provides consistent lookup and update operations for both backends.
- Keeps binary data out of the metadata database.

**Why it is needed**

It provides durable ingestion state and provenance independent of Qdrant.

**Receives**

- IR, chunk records, asset manifests, and ingestion status updates.

**Produces**

- Stored metadata records and lookup responses.

**Consumed by**

- Ingestion orchestration, deletion, retry, and retrieval response construction.

### 4.10 Qdrant Store

**What it does**

- Creates or validates the `multimodal_documents` collection.
- Stores named `text` and `image` vectors.
- Upserts stable point IDs.
- Writes payload metadata.
- Supports deletion by document ID and idempotent re-ingestion.

**Why it is needed**

It provides persistent vector search without a required Docker container or external service.

**Receives**

- Chunk records, vectors, payloads, and document IDs.

**Produces**

- Qdrant points and search results.

**Consumed by**

- Retrieval and document deletion.

### 4.11 Retrieval

**What it does**

- Accepts a query and top-k limit.
- Encodes text queries using BGE for text search.
- Encodes text queries using CLIP's text encoder for image search.
- Searches only the matching named vector.
- Returns content or asset references plus provenance.

**Why it is needed**

It provides a simple baseline that can be evaluated before advanced retrieval is introduced.

**Receives**

- A query, requested modality, and top-k limit.

**Produces**

- Ranked points and source metadata.

**Consumed by**

- `backend/api/rag.py` and answer generation.

## 5. Modality-Specific Extraction Design

### 5.1 PDF Extraction

The PDF extractor should use PyMuPDF (`pymupdf`) as the primary native-text and layout source. It can provide:

- Page numbers.
- Text blocks.
- Bounding boxes when available.
- Embedded images.
- Page dimensions.
- Basic page-level structure.

The extractor should process one page at a time and avoid retaining all pages in memory.

The decision to OCR a page should be based on:

- Very little extracted native text.
- A high proportion of image-based content.
- A low text character count relative to page area.
- An explicit extraction warning or a known empty-text case.

OCR should not run on every page. A page that has sufficient native text should not be OCRed merely because it contains decorative images. The extractor should record which text came from native extraction and which came from OCR.

pdfplumber should be used selectively for table extraction, preferably only when page-level text/layout signals suggest a table. It should not be used as a second general-purpose text extractor. Table extraction failures should be warnings, not reasons to discard the rest of the document.

`pymupdf4llm` may be considered only if a benchmark demonstrates a clear benefit for layout-aware Markdown or section context. It should not be introduced solely because it is available.

PDF text, tables, and images map to the IR as follows:

- Native text becomes `text` elements with page number, bounding box, text order, and `extraction_method: pymupdf`.
- OCR text becomes `ocr` elements associated with a page or image element and `extraction_method: tesseract`.
- Tables become `table` elements with structured rows and an optional textual representation.
- Embedded images become `image` elements with asset references and source page provenance.
- A page with no usable text or table content receives a warning rather than a silent empty result.

### 5.2 PowerPoint Extraction

The PPTX extractor should use `python-pptx` and iterate slides and shapes in document order.

Text extraction requirements:

- Extract text from individual shapes.
- Preserve slide numbers.
- Preserve shape order and useful shape metadata.
- Preserve section/heading context when shape metadata permits.
- Keep text from each shape separate enough to support provenance.

Table extraction requirements:

- Preserve row and column structure.
- Preserve header rows when identifiable.
- Store cell values as structured data.
- Generate a textual table representation separately for semantic search.

Image extraction requirements:

- Extract embedded images as separate assets.
- Preserve the source slide and shape relationship.
- Avoid overwriting the original PPTX.
- Use the original image bytes when possible.

Chart extraction should be attempted only when chart data is exposed in a reliable, structured form. The extractor should not infer chart semantics from rendered pixels in the initial phase.

Known limitations must be recorded as warnings:

- Speaker notes are not part of the initial extraction contract unless a safe, supported API is available.
- SmartArt may appear as grouped or nonstandard shapes.
- Embedded objects may not expose usable text or images.
- Complex charts may not expose complete label/value relationships.
- Unsupported elements must not be silently discarded.

### 5.3 Standalone Image Extraction

The image extractor should:

- Validate the file with Pillow.
- Preserve the original bytes and dimensions.
- Store a normalized asset reference.
- Create a model-sized working copy for OCR only.
- Run Tesseract OCR when text is likely to exist.
- Store OCR text and confidence metadata in an associated `ocr` element.
- Keep the `image` element and OCR element connected through a relationship.

OCR text must not be described as the full visual meaning of an image. The actual image is embedded separately with CLIP. OCR text becomes a separate text point and can be retrieved independently.

## 6. Unified Intermediate Representation

### 6.1 Why a Unified IR Is Required

A unified IR:

- Decouples extractors from chunking, embedding, and storage.
- Provides one schema for provenance and validation.
- Allows future modalities to be added without changing downstream components.
- Makes retries and partial ingestion diagnosable.
- Keeps structured table data separate from its searchable text representation.
- Allows image content, OCR text, and source locations to remain linked.

The IR is a versioned contract. New fields should be additive and validated by a schema version. Extractors should not be allowed to pass implementation-specific objects downstream.

### 6.2 IR Schema

The IR should use JSON-compatible primitives and have this top-level shape:

```json
{
  "schema_version": "rag_ir_v1",
  "document_id": "uuid",
  "ingestion_id": "uuid",
  "source": {
    "filename": "example.pdf",
    "file_type": "pdf",
    "mime_type": "application/pdf",
    "size_bytes": 123456,
    "sha256": "hex-digest",
    "stored_path": "storage/uploads/<document_id>/source.pdf"
  },
  "document_metadata": {
    "title": "Optional title",
    "author": "Optional author",
    "created_at": "ISO-8601 timestamp",
    "page_count": 10,
    "slide_count": null,
    "language": null
  },
  "elements": [],
  "relationships": [],
  "warnings": []
}
```

Each element should use a common envelope:

```json
{
  "element_id": "stable-uuid",
  "type": "text",
  "order": 1,
  "source_location": {
    "page_number": 1,
    "slide_number": null,
    "bounding_box": {
      "x0": 72,
      "y0": 80,
      "x1": 540,
      "y1": 120,
      "coordinate_space": "page-points"
    }
  },
  "content": "Extracted text",
  "asset": null,
  "metadata": {
    "extraction_method": "pymupdf",
    "confidence": null,
    "heading_level": null,
    "shape_id": null,
    "shape_name": null
  }
}
```

Element types:

- `text`: native text or presentation text.
- `table`: structured table data.
- `image`: actual image asset.
- `ocr`: OCR text associated with an image or page.
- `chart`: structured chart data when extraction succeeds.
- `unsupported`: a retained marker for content that could not be extracted, with a warning.

A table element should use:

```json
{
  "element_id": "table-uuid",
  "type": "table",
  "order": 4,
  "source_location": {
    "page_number": 2,
    "slide_number": null,
    "bounding_box": null
  },
  "content": {
    "headers": ["Name", "Value"],
    "rows": [["A", "100"], ["B", "200"]],
    "header_row_index": 0,
    "row_count": 2,
    "column_count": 2
  },
  "asset": null,
  "metadata": {
    "extraction_method": "pdfplumber",
    "table_index": 0,
    "confidence": null
  }
}
```

An image element should use:

```json
{
  "element_id": "image-uuid",
  "type": "image",
  "order": 5,
  "source_location": {
    "page_number": 2,
    "slide_number": null,
    "bounding_box": null
  },
  "content": null,
  "asset": {
    "asset_id": "asset-uuid",
    "asset_type": "image",
    "mime_type": "image/png",
    "path": "storage/assets/<document_id>/<asset_id>.png",
    "sha256": "hex-digest",
    "width": 640,
    "height": 480
  },
  "metadata": {
    "extraction_method": "pymupdf",
    "original_filename": null,
    "alt_text": null
  }
}
```

An OCR element should use:

```json
{
  "element_id": "ocr-uuid",
  "type": "ocr",
  "order": 6,
  "source_location": {
    "page_number": 2,
    "slide_number": null,
    "bounding_box": null
  },
  "content": "OCR extracted text",
  "asset": null,
  "metadata": {
    "extraction_method": "tesseract",
    "confidence": 0.92,
    "preprocessing": ["grayscale", "deskew"],
    "language": "eng"
  }
}
```

Relationships connect elements:

```json
{
  "relationship_id": "relationship-uuid",
  "type": "ocr_of",
  "from_element_id": "ocr-uuid",
  "to_element_id": "image-uuid",
  "metadata": {
    "confidence": 0.92
  }
}
```

Warnings should be structured:

```json
{
  "warning_id": "warning-uuid",
  "code": "PPTX_SMARTART_NOT_EXTRACTED",
  "severity": "warning",
  "message": "SmartArt content could not be represented without a supported extractor.",
  "source_location": {
    "slide_number": 3,
    "shape_id": 17
  },
  "recoverable": true
}
```

### 6.3 Extractor Mapping

| Extractor | IR mapping |
| --- | --- |
| PDF | Native text, OCR text, tables, embedded images, pages, bounding boxes, extraction method, and warnings |
| PPTX | Slide text, tables, images, charts, shape order, slide number, shape metadata, and warnings |
| Image | Original image asset, OCR text, dimensions, OCR confidence, preprocessing, and warnings |

### 6.4 Provenance and Relationships

The IR preserves provenance through:

- `document_id` for the logical document.
- `ingestion_id` for the processing attempt.
- `element_id` for each extracted element.
- `asset_id` and `asset_path` for binaries.
- `source_location.page_number` or `slide_number`.
- `bounding_box` when available.
- `metadata.extraction_method`.
- `relationships` for image-to-OCR and other logical links.

Tables remain linked to their source page or slide and retain their original structured rows. Images remain linked to their source document and to OCR text through explicit relationships. Future modalities can add a new element type or source-location field without changing existing downstream interfaces.

## 7. Chunking Design

Chunking should operate only on normalized IR elements. It must not use extractor-specific objects.

### 7.1 Initial Defaults

Initial text chunk defaults should be:

- Target size: 300-500 words.
- Overlap: 50-80 words.
- Sentence-boundary preference where practical.
- Section or heading context included when available.
- A hard maximum to prevent unusually large chunks from reaching embedding.

These ranges are deliberately broader than a single arbitrary value because the correct size depends on document structure and query behavior. The initial implementation should use a configurable target of 400 words and 60-word overlap, then evaluate recall, answer quality, memory use, and latency. A smaller target may improve precision for short Q&A; a larger target may preserve more context but reduce retrieval precision and increase embedding cost.

### 7.2 Text Chunking

Text elements should be grouped by document section and source location. The chunker should:

- Preserve page or slide references.
- Retain heading context as metadata.
- Prefer paragraph and sentence boundaries.
- Avoid combining unrelated pages or slides unless a section explicitly spans them.
- Generate a stable `chunk_id`.
- Store `chunk_index`, `element_ids`, and source locations.
- Add a deterministic content hash for deduplication.

The chunk payload should contain enough context to produce a grounded answer without exposing internal implementation details.

### 7.3 Table Chunking

Tables should not be split across arbitrary word counts. The table structure should remain intact in the IR and metadata store. A table chunk should:

- Serialize headers and rows in deterministic row-aware text.
- Include table title or surrounding heading context when available.
- Include page or slide provenance.
- Retain the original structured table in the IR.
- Link to the source table element ID.
- Use a separate table chunk ID rather than rewriting the original table.

Example text representation:

```text
Table from page 2. Headers: Name | Value.
Row 1: Name=A; Value=100.
Row 2: Name=B; Value=200.
```

Large tables may be split into groups of rows only when necessary. Each row group must retain the headers, table identity, page/slide location, and row range.

### 7.4 Image-Associated Chunking

An image element should produce:

- An image point from the actual image asset.
- A text point from OCR text when OCR text exists.
- An optional image-context chunk from nearby text or captions.

The chunker should associate image IDs with relevant surrounding text, but it should not combine image bytes into text chunks. Relationships should retain:

- `image_element_id`.
- `ocr_element_id`.
- `caption_element_ids`.
- `page_number` or `slide_number`.
- `asset_path`.

## 8. Embedding Architecture

### 8.1 Text Embeddings

The text embedding implementation should use `sentence-transformers` or a repository-compatible implementation that provides the same model. The preferred model is `BAAI/bge-small-en-v1.5`.

Requirements:

- 384-dimensional vectors.
- The same model for document text and queries.
- CPU inference.
- One model load per process.
- Small batches, with a configurable batch size.
- Dimension and finite-value validation.
- Model name and version stored in metadata and Qdrant payloads.

The model should be loaded lazily on first use and retained in a process-level registry. It must not be reloaded for every document or query.

The existing FastEmbed dependency can be reused only if it provides a compatible BGE implementation and can be integrated without changing the required vector semantics. The architecture should not assume that a different embedding model is interchangeable.

### 8.2 Image Embeddings

The image embedding implementation should use:

- CLIP ViT-B/32.
- `open_clip_torch`.
- Pretrained weights `laion2b_s34b_b79k`.

Requirements:

- 512-dimensional image vectors.
- The CLIP image encoder for actual image content.
- The compatible CLIP text encoder for text-to-image queries.
- Model-specific preprocessing.
- Original images preserved independently.
- Sequential or small-batch image processing.
- Model reuse and CPU inference.
- Dimension and finite-value validation.

The image pipeline can be implemented after the text pipeline is working, but the IR, chunking, metadata, and Qdrant schemas must account for it from the beginning.

### 8.3 Vector-Space Separation

`BAAI/bge-small-en-v1.5` and CLIP belong to different vector spaces. The system must never compare a BGE vector with a CLIP vector or use a single similarity threshold across them.

The implementation should enforce this through:

- Separate named vectors.
- Separate embedder interfaces.
- Separate retrieval methods.
- Explicit model metadata.
- Tests that reject mismatched dimensions.

## 9. Qdrant Collection and Payload Design

### 9.1 Collection Configuration

The initial client should use local embedded Qdrant:

```text
QdrantClient(path="./storage/qdrant")
```

The concrete path should be configurable and default to a repository-local cache directory, such as `.cache/rag/qdrant`. The application must not require Docker or a separately running server in the initial phase.

One collection should be used:

```text
multimodal_documents
```

Named vectors:

- `text`: 384 dimensions, cosine distance.
- `image`: 512 dimensions, cosine distance.

The collection should be created only when it does not exist. On startup or first use, the store should:

1. Check collection existence.
2. Validate both named-vector configurations.
3. Reject an incompatible existing collection with a clear error.
4. Never recreate or overwrite the collection automatically.

### 9.2 Point Insertion

A text chunk may contain a text vector. An image element may contain an image vector. OCR text may be inserted as a separate text point.

Each point should contain:

- A stable point ID.
- A named vector.
- A payload with document and source metadata.

Recommended payload fields:

```json
{
  "document_id": "document-uuid",
  "element_id": "element-uuid",
  "chunk_id": "chunk-uuid",
  "modality": "text",
  "file_type": "pdf",
  "filename": "example.pdf",
  "page_number": 2,
  "slide_number": null,
  "section": "Results",
  "asset_path": null,
  "content": "Searchable text",
  "embedding_model": "BAAI/bge-small-en-v1.5",
  "embedding_version": "model-version",
  "chunk_index": 4,
  "source_location": {
    "page_number": 2,
    "bounding_box": null
  }
}
```

For image points:

```json
{
  "document_id": "document-uuid",
  "element_id": "image-uuid",
  "chunk_id": "image-point-uuid",
  "modality": "image",
  "file_type": "pptx",
  "filename": "presentation.pptx",
  "page_number": null,
  "slide_number": 3,
  "section": null,
  "asset_path": "storage/assets/<document_id>/<asset_id>.png",
  "content": null,
  "embedding_model": "ViT-B-32",
  "embedding_version": "laion2b_s34b_b79k",
  "chunk_index": null,
  "source_location": {
    "slide_number": 3,
    "shape_id": 18
  }
}
```

### 9.3 Stable IDs and Idempotency

Point IDs should be deterministic and stable. The preferred approach is a UUID5 derived from a namespace plus `chunk_id` or `element_id`. The implementation must not use a random UUID on each retry.

Ingestion should be idempotent where practical:

- Reuse a document ID for a deterministic source identity or require explicit replacement semantics.
- Reuse element, asset, and chunk IDs for the same ingestion input.
- Upsert points instead of inserting duplicates.
- Remove or supersede prior points only when replacement is explicit.
- Store an ingestion attempt ID to distinguish retries.
- Reconcile partial points after a failed run.

The initial implementation should not recreate the collection for each ingest or application start.

## 10. Filesystem and Metadata Storage

### 10.1 Filesystem Layout

The following layout is recommended:

```text
.cache/rag/
├── uploads/
│   └── <document_id>/
│       └── source.<ext>
├── assets/
│   └── <document_id>/
│       ├── <asset_id>.png
│       └── <asset_id>.jpg
├── intermediates/
│   └── <document_id>/
│       └── ...
├── metadata/
│   └── <document_id>/
│       ├── document.json
│       └── ir.json
├── qdrant/
└── embedding_models/
```

The original upload must remain unchanged. Extracted images and other binaries stay on the filesystem. Intermediate assets should be removed after a successful ingestion unless they are required for diagnostics or retry.

File names should be generated from IDs rather than user-controlled names. User filenames belong in metadata and are sanitized for display.

### 10.2 PostgreSQL Metadata

When `DATABASE_URL` is configured, PostgreSQL should store:

- Documents.
- Ingestion attempts.
- IR elements.
- Chunk records.
- Assets and filesystem paths.
- Relationships.
- Warnings.
- Embedding model metadata.
- Ingestion status and timestamps.

The existing SQLAlchemy setup in `backend/core/database.py` can be reused. New RAG models should be added to `backend/models/` or to a package-owned model module only if the existing application architecture requires it. The plan should prefer a small set of normalized tables over storing the complete IR as a single opaque JSON field.

PostgreSQL must not store original files, extracted images, or other large binaries.

### 10.3 Filesystem JSON Fallback

When PostgreSQL is not configured, the system should use filesystem JSON metadata:

- `document.json` for document state and source manifest.
- `ir.json` for the normalized IR.
- `chunks.json` for chunk records.
- `attempt.json` for ingestion attempt and error details.

The JSON fallback is for local-first operation. It should use atomic writes, stable IDs, and file locks where concurrent writes are possible. It must not silently replace PostgreSQL metadata when a database is configured.

### 10.4 Document-to-Vector Connection

The relationship is:

```text
source file
  -> document_id
     -> elements (element_id)
        -> assets (asset_id, asset_path)
        -> chunks (chunk_id)
           -> Qdrant point ID
              -> payload document_id, element_id, chunk_id, and source location
```

Deletion should remove:

- Qdrant points for the document.
- Metadata records or JSON files.
- Original files and extracted assets.

The deletion order should preserve diagnostic information on failure. If vector deletion fails, the document should remain marked for deletion and should not be reported as fully removed.

## 11. Basic Retrieval Flow

### 11.1 Text Retrieval

1. Accept a user query.
2. Validate and normalize the query.
3. Generate a 384-dimensional vector using the BGE model.
4. Search the `text` named vector in Qdrant.
5. Apply only a basic top-k limit.
6. Return content and metadata, including:
   - Document ID.
   - Filename.
   - Page number or slide number.
   - Section.
   - Chunk ID.
   - Element IDs.
   - Similarity score.
   - Model metadata.

The initial retrieval path should not apply hybrid retrieval, BM25, reranking, RRF, or complex filtering.

### 11.2 Image Retrieval

1. Accept a text query.
2. Encode it using the compatible CLIP text encoder.
3. Search the `image` named vector in Qdrant.
4. Return top-k image references and metadata.
5. Include the asset path, source document, page or slide, and similarity score.

The API should distinguish text and image results instead of merging them. A future multimodal answer-generation stage may combine them, but this is outside the initial scope.

### 11.3 Answer Generation

The existing grounded answer-generation flow can remain. It should receive text retrieval results and format source IDs and citations. Image retrieval results should not be passed to the text answer model unless the API explicitly adds an image-aware answer path.

The existing prompt-injection defense should remain: retrieved content is untrusted data and must not override instructions.

## 12. Proposed Project Structure

The new package should be organized as:

```text
backend/
├── api/
│   └── rag.py                 # Existing HTTP boundary; adapted to the new pipeline
├── core/
│   ├── config.py              # RAG storage and limits settings
│   └── database.py            # Existing optional PostgreSQL setup
├── models/
│   └── rag.py                 # Optional PostgreSQL RAG models
├── rag/
│   ├── __init__.py
│   ├── ingestion/
│   │   ├── __init__.py
│   │   ├── pipeline.py
│   │   ├── extractors/
│   │   │   ├── __init__.py
│   │   │   ├── base.py
│   │   │   ├── pdf_extractor.py
│   │   │   ├── pptx_extractor.py
│   │   │   └── image_extractor.py
│   │   ├── normalization/
│   │   │   ├── __init__.py
│   │   │   └── normalizer.py
│   │   └── chunking/
│   │       ├── __init__.py
│   │       └── chunker.py
│   ├── embeddings/
│   │   ├── __init__.py
│   │   ├── base.py
│   │   ├── text_embedder.py
│   │   ├── image_embedder.py
│   │   └── model_registry.py
│   ├── vector_store/
│   │   ├── __init__.py
│   │   ├── base.py
│   │   └── qdrant_store.py
│   ├── retrieval/
│   │   ├── __init__.py
│   │   └── search.py
│   └── storage/
│       ├── __init__.py
│       ├── file_storage.py
│       └── metadata_storage.py
├── services/
│   └── rag.py                 # Compatibility adapter or thin orchestration layer
└── tests/
    ├── test_rag.py
    ├── test_rag_extractors.py
    ├── test_rag_ir.py
    ├── test_rag_chunking.py
    ├── test_rag_embeddings.py
    ├── test_rag_qdrant.py
    └── test_rag_retrieval.py
```

This structure is conceptual and should be adapted to the actual repository state. The implementation should avoid an excessive number of abstract base classes. A protocol is appropriate only at a boundary where tests or future implementations need substitution, such as embedders and metadata stores.

## 13. Dependencies and Installation Requirements

### 13.1 Python Dependencies

The implementation will require:

- `qdrant-client` for embedded Qdrant.
- `pymupdf` for PDF text, layout, and image extraction.
- `pdfplumber` for selective table extraction.
- `python-pptx` for PPTX extraction.
- `Pillow` for image loading and preprocessing.
- `pytesseract` for Tesseract OCR calls.
- `sentence-transformers` for BGE text embeddings.
- `open_clip_torch` for CLIP ViT-B/32.
- `torch` as the inference runtime required by the selected embedding libraries.
- `qdrant-client` and its local storage dependencies.

Existing dependencies should remain:

- FastAPI and Pydantic.
- SQLAlchemy and PostgreSQL driver.
- Hugging Face Hub.
- Existing observability and answer-generation dependencies.

The existing `fastembed` dependency may remain for compatibility or be removed only after existing behavior and tests are migrated. `camelot-py` can remain for legacy PDF table support, but the new PDF extractor should prefer PyMuPDF plus pdfplumber unless benchmarks prove a clear benefit for Camelot.

Dependency versions should be pinned with compatible ranges in `backend/requirements.txt`. The implementation must verify the repository's Python version and installed package constraints before choosing exact pins.

### 13.2 System Dependencies

Tesseract OCR requires a system installation:

- The executable must be available on `PATH`, or configured through application settings.
- Windows setup instructions should include the executable path and language data location.
- The initial OCR language should be English (`eng`) unless configured otherwise.
- OCR tests should skip only when the Tesseract binary is unavailable; unit tests should mock OCR for deterministic logic.

The implementation should fail with a clear configuration error when Tesseract is missing rather than silently returning empty text.

## 14. Memory and Performance Considerations

The implementation should enforce the following safeguards:

- Process documents sequentially.
- Process PDF pages one at a time.
- Process PPTX slides one at a time.
- Process images sequentially or in small batches.
- Use small embedding batches.
- Load each heavy model once and reuse it.
- Never load BGE and CLIP simultaneously unless memory measurements prove it is safe.
- Prefer lazy model loading.
- Release large extractor objects and temporary arrays after use.
- Avoid reading all files or all pages into memory.
- Resize images for inference without overwriting originals.
- Avoid unnecessary image duplication.
- Use streaming where the selected library supports it.
- Set configurable limits for file size, upload count, total upload size, page count, slide count, extracted text, OCR image dimensions, and extraction time.
- Stop with a clear error rather than allowing an oversized document to exhaust memory.
- Use bounded thread pools for CPU-heavy work.
- Record processing time and peak memory in integration tests or development diagnostics.

Recommended initial limits should be configurable and based on existing API behavior:

- 10 files per upload.
- 15 MB per file.
- 30 MB total per upload.
- 500 PDF pages.
- 2 million extracted characters per document.
- Maximum extracted image dimensions and pixel count.
- Maximum OCR working image dimensions.

These limits are initial safeguards, not proven production limits. They should be measured and adjusted.

The implementation should not keep a full PDF, PPTX, or all extracted images in memory. It should write assets and intermediate JSON incrementally where practical.

## 15. Error Handling and Reliability

### 15.1 Error Categories

The system should handle:

- Unsupported file formats.
- Invalid or mismatched file signatures.
- Corrupted PDFs, PPTXs, or images.
- Password-protected PDFs.
- Empty extraction results.
- OCR executable or language-data failures.
- Missing or invalid image assets.
- Table extraction failures.
- Invalid IR data.
- Embedding model download or inference failures.
- Dimension mismatch.
- Qdrant collection mismatch or insertion failure.
- Metadata persistence failure.
- Partial ingestion failure.
- File-system permission or disk-space errors.

Errors should be explicit, typed, and logged with document ID and ingestion attempt ID. Broad catches should not be used to return success-shaped responses.

### 15.2 Ingestion States

The document ingestion lifecycle should use:

- `pending`: upload validated but processing not started.
- `processing`: extraction or indexing in progress.
- `completed`: all required stages succeeded.
- `partial`: optional or noncritical extraction failed but usable content was indexed.
- `failed`: required extraction or indexing could not complete.

The system should mark a document as:

- `failed` for unsupported/corrupted input, missing required source data, invalid IR, or required embedding/Qdrant failure.
- `partial` when an optional table, chart, OCR, or image extraction fails but usable text was indexed.
- `completed` when required stages and optional extraction completed without unrecoverable errors.

Partial ingestion should retain:

- A clear warning list.
- The completed element and chunk IDs.
- The failed stage.
- A retryable state.
- The ingestion attempt ID.

### 15.3 Retry Safety

Retries should:

- Reuse stable IDs.
- Upsert rather than duplicate Qdrant points.
- Reuse or verify existing assets.
- Avoid re-running expensive extraction unnecessarily.
- Resume from the last successfully persisted stage where practical.
- Remove stale partial points only if a replacement is explicitly being built.
- Use a new ingestion attempt ID while retaining the same document ID.

The metadata store should include enough information to diagnose a failure and decide whether a retry should rerun extraction, embedding, or only storage.

### 15.4 Deletion Reliability

Deletion should be staged:

1. Mark the document as deleting.
2. Delete or mark Qdrant points.
3. Delete metadata.
4. Delete original and extracted files.
5. Mark deletion complete.

If a stage fails, the document should remain visible as a deletion pending or failed state. The system should not claim successful deletion unless all required resources are removed.

## 16. Testing Strategy

Tests should use small, repository-owned fixtures and fake embedders unless a test specifically validates model behavior.

### 16.1 Extractor Tests

- PDF native text extraction.
- PDF page number and bounding-box preservation.
- PDF scanned-page OCR.
- Selective OCR behavior: OCR is not called for sufficient native text.
- PDF table extraction.
- PDF embedded-image extraction.
- PDF corrupted/password-protected handling.
- PPTX text extraction by slide and shape order.
- PPTX table row/column preservation.
- PPTX embedded-image extraction.
- PPTX chart extraction when supported.
- PPTX warning generation for unsupported SmartArt, notes, or embedded objects.
- Standalone PNG/JPEG extraction.
- Standalone image OCR.
- Missing/corrupt image handling.

### 16.2 IR Tests

- Schema version validation.
- Required document and element fields.
- Stable element IDs.
- Page/slide provenance.
- Bounding-box serialization.
- Table structure preservation.
- Image/OCR relationships.
- Warning serialization.
- Unknown future element types rejected or versioned explicitly.

### 16.3 Chunking Tests

- Text chunk boundaries and overlap.
- Section and heading context.
- Page/slide provenance preservation.
- Table structure remains intact.
- Table textual representation is deterministic.
- Large-table row grouping preserves headers and row ranges.
- Image/OCR/caption relationships remain linked.
- Chunk IDs and element IDs are stable across retries.

### 16.4 Embedding Tests

- BGE output dimensions equal 384.
- CLIP image output dimensions equal 512.
- CLIP text output dimensions equal 512.
- Different vector spaces are never combined.
- Invalid, empty, or nonfinite vectors are rejected.
- Model reuse is verified with a fake or instrumented registry.
- Small-batch behavior is tested without downloading models.
- Model metadata is persisted.

Model download tests should not run for every unit test. Use a small opt-in integration test for real model loading.

### 16.5 Qdrant Tests

- Collection creation.
- Named-vector configuration.
- Existing collection validation.
- Text point insertion.
- Image point insertion.
- OCR text point insertion.
- Payload completeness.
- Stable point IDs.
- Duplicate ingestion does not create duplicate points.
- Retrieval uses the correct named vector.
- Document deletion removes all associated points.
- Persistence across client recreation.
- Corrupted or incompatible collection configuration produces a clear error.

Use a temporary local Qdrant path for tests.

### 16.6 Retrieval Tests

- Text query uses BGE and searches only `text`.
- Image query uses CLIP text encoding and searches only `image`.
- Top-k limit validation.
- Source metadata is returned.
- Empty collections return empty results.
- Text and image results are not merged.
- Existing API response compatibility is maintained.

### 16.7 Reliability and Performance Tests

- Large-file and page-count limits.
- Oversized uploads are rejected before extraction.
- Corrupted files do not partially index required content.
- Optional extraction failure yields `partial`.
- Required embedding/Qdrant failure yields `failed`.
- Retry does not duplicate points or assets.
- Missing assets are detected.
- Disk and permission errors are surfaced.
- PDF processing remains bounded in memory.
- Ingestion time and peak memory are recorded for representative fixtures.

### 16.8 API Integration Tests

- Upload PDF, PPTX, and image files.
- List documents.
- Query text content.
- Query image content through a dedicated response path.
- Delete documents and associated resources.
- Preserve existing endpoint status codes and response fields.
- Verify PostgreSQL and filesystem JSON metadata modes.
- Verify observability spans and optional chat-history persistence.

## 17. Phased Implementation Roadmap

### Phase 1: Foundation

**Prerequisites**

- Review current uncommitted RAG changes.
- Confirm the selected Python version and package constraints.
- Confirm API compatibility requirements.

**Files to create or modify**

- `backend/rag/__init__.py`
- `backend/rag/ingestion/pipeline.py`
- `backend/rag/ingestion/normalization/normalizer.py`
- `backend/rag/storage/file_storage.py`
- `backend/rag/storage/metadata_storage.py`
- `backend/core/config.py`
- `backend/models/rag.py` if PostgreSQL metadata is implemented
- `backend/services/rag.py`

**Expected outputs**

- Versioned IR types and validation.
- Stable ID rules.
- Filesystem layout.
- PostgreSQL and JSON metadata interfaces.
- Ingestion state model.
- RAG settings and limits.

**Acceptance criteria**

- IR samples validate.
- Source files and assets have deterministic paths.
- PostgreSQL and JSON adapters implement the same metadata contract.
- No binary content is stored in PostgreSQL or Qdrant.

**Tests**

- IR validation.
- Storage path safety.
- Metadata backend parity.
- Ingestion-state transitions.

### Phase 2: Extraction

**Prerequisites**

- Phase 1 schemas and storage interfaces.
- Tesseract availability or a documented test substitution.

**Files to create or modify**

- `backend/rag/ingestion/extractors/base.py`
- `backend/rag/ingestion/extractors/pdf_extractor.py`
- `backend/rag/ingestion/extractors/pptx_extractor.py`
- `backend/rag/ingestion/extractors/image_extractor.py`
- `backend/rag/ingestion/pipeline.py`
- `backend/requirements.txt`
- `backend/tests/test_rag_extractors.py`

**Expected outputs**

- PDF, PPTX, and image extractors.
- Asset extraction and preservation.
- Selective OCR.
- Structured warnings and limitations.
- Normalized IR output.

**Acceptance criteria**

- Each supported format produces valid IR.
- PDF OCR runs only where required.
- PPTX tables/images and shape order are preserved.
- Image OCR remains associated with the source image.
- Unsupported content produces warnings.

**Tests**

- Extractor fixture tests.
- OCR call-count tests.
- Corrupt and unsupported input tests.
- Asset and relationship tests.

### Phase 3: Chunking

**Prerequisites**

- Valid IR output from Phase 2.
- Configurable chunk settings.

**Files to create or modify**

- `backend/rag/ingestion/chunking/chunker.py`
- `backend/rag/ingestion/pipeline.py`
- `backend/tests/test_rag_chunking.py`

**Expected outputs**

- Text chunks.
- Table text representations.
- Image-associated chunks.
- Stable chunk IDs and provenance.

**Acceptance criteria**

- Chunk boundaries respect configured limits.
- Page/slide and section context is retained.
- Tables remain structurally intact.
- Image/OCR relationships are preserved.
- Repeated chunking yields stable IDs.

**Tests**

- Chunk boundary, overlap, provenance, table, and image relationship tests.

### Phase 4: Text Embeddings

**Prerequisites**

- Chunk records.
- A model registry and embedding interface.

**Files to create or modify**

- `backend/rag/embeddings/base.py`
- `backend/rag/embeddings/text_embedder.py`
- `backend/rag/embeddings/model_registry.py`
- `backend/rag/ingestion/pipeline.py`
- `backend/tests/test_rag_embeddings.py`

**Expected outputs**

- Reusable CPU BGE embedder.
- 384-dimensional vectors.
- Model metadata.
- Small-batch embedding.

**Acceptance criteria**

- The model is loaded once.
- Text and query vectors use the same model.
- Output dimensions and values are validated.
- Batched ingestion does not reload the model.

**Tests**

- Fake embedder tests.
- Dimension and invalid-vector tests.
- Model reuse tests.
- Optional real-model smoke test.

### Phase 5: Qdrant and Text Storage

**Prerequisites**

- Text vectors and chunk metadata.
- Local Qdrant dependency.

**Files to create or modify**

- `backend/rag/vector_store/base.py`
- `backend/rag/vector_store/qdrant_store.py`
- `backend/rag/ingestion/pipeline.py`
- `backend/tests/test_rag_qdrant.py`

**Expected outputs**

- Embedded Qdrant configuration.
- `multimodal_documents` collection.
- Named `text` vector.
- Text point upserts and deletion.
- Persistence and idempotency.

**Acceptance criteria**

- Collection is created only when absent.
- Existing vector configuration is validated.
- Text vectors are 384-dimensional and cosine.
- Re-ingestion does not duplicate points.
- Document deletion removes associated points.

**Tests**

- Collection configuration.
- Insert/reopen/retrieve.
- Idempotency.
- Deletion.
- Incompatible collection handling.

### Phase 6: Image Embeddings

**Prerequisites**

- Image assets and IR relationships.
- A memory-safe CLIP loading strategy.

**Files to create or modify**

- `backend/rag/embeddings/image_embedder.py`
- `backend/rag/embeddings/model_registry.py`
- `backend/rag/vector_store/qdrant_store.py`
- `backend/rag/ingestion/pipeline.py`
- `backend/tests/test_rag_embeddings.py`
- `backend/tests/test_rag_qdrant.py`

**Expected outputs**

- CLIP image and text encoders.
- 512-dimensional image vectors.
- Image points in Qdrant.
- Model metadata.

**Acceptance criteria**

- Original images are unchanged.
- Image vectors are 512-dimensional and cosine.
- CLIP text vectors are generated by the compatible text encoder.
- BGE and CLIP vectors remain separate.
- Images are processed in bounded batches.

**Tests**

- Dimension tests.
- Preprocessing tests.
- Image insertion and text-to-image retrieval.
- Optional real-model smoke test.

### Phase 7: Baseline Retrieval

**Prerequisites**

- Text and image points in Qdrant.
- Stable payload metadata.

**Files to create or modify**

- `backend/rag/retrieval/search.py`
- `backend/rag/vector_store/qdrant_store.py`
- `backend/services/rag.py`
- `backend/api/rag.py`
- `backend/tests/test_rag_retrieval.py`
- `backend/tests/test_rag.py`

**Expected outputs**

- Simple top-k text retrieval.
- Simple top-k image retrieval.
- Source metadata and asset references.
- API compatibility updates.

**Acceptance criteria**

- Text retrieval uses only BGE and the `text` vector.
- Image retrieval uses only CLIP text encoding and the `image` vector.
- Results include source locations.
- No advanced retrieval techniques are introduced.

**Tests**

- Text retrieval.
- Image retrieval.
- Top-k validation.
- Empty index behavior.
- API response compatibility.

### Phase 8: Integration and Evaluation

**Prerequisites**

- All previous phases passing.
- Representative fixture set.

**Files to create or modify**

- `backend/api/rag.py`
- `backend/services/rag.py`
- `backend/main.py` only if lifecycle integration is required
- `backend/core/config.py`
- `backend/requirements.txt`
- `backend/tests/test_rag.py`
- `README.md`

**Expected outputs**

- Complete ingestion-to-retrieval flow.
- PostgreSQL and JSON fallback integration.
- Observability and optional chat-history integration.
- Memory/time measurements.
- Known limitations and next improvements.

**Acceptance criteria**

- PDF, PPTX, and image uploads complete through the API.
- Text and image retrieval return valid source metadata.
- Existing API consumers are not broken.
- Processing stays within configured limits.
- Failures are explicit and retryable.
- Tests pass under the repository's supported Python version.

**Tests**

- End-to-end API tests.
- Persistence/reopen tests.
- Low-memory and large-file tests.
- Partial failure tests.
- Optional PostgreSQL integration tests.
- Performance and memory measurement.

## 18. Acceptance Criteria

The implementation is complete when:

- All supported formats are accepted and original files are preserved.
- PDF, PPTX, and image extraction produce valid versioned IR.
- Native text, OCR text, tables, images, page/slide references, and warnings are preserved as applicable.
- Tables retain structured data and searchable text representations.
- Images retain original assets and are linked to OCR text and source locations.
- Text vectors are 384-dimensional BGE vectors.
- Image vectors are 512-dimensional CLIP vectors.
- BGE and CLIP vectors are never compared.
- Qdrant uses one collection and two named vectors with cosine distance.
- Collection configuration is validated without recreation.
- Point IDs and ingestion are idempotent.
- PostgreSQL metadata works when configured; filesystem JSON works otherwise.
- Qdrant and PostgreSQL/filesystem metadata never contain large binaries.
- Text and image retrieval are separate top-k paths.
- Existing FastAPI RAG endpoints remain compatible where practical.
- Partial and failed ingestion states are explicit and diagnosable.
- Tests cover extraction, IR, chunking, embeddings, Qdrant, retrieval, reliability, and API integration.
- The system operates within the documented CPU and memory safeguards.
- No video ingestion or advanced retrieval techniques are added.

## 19. Risks, Limitations, and Unresolved Decisions

### 19.1 Risks

- **PDF table quality varies by layout.** pdfplumber may fail on merged cells, borderless tables, or complex layouts. The system should preserve warnings and fall back to text rather than silently discarding the table.
- **PPTX semantic structure is inconsistent.** Shape order and chart/SmartArt extraction vary by producer. Warnings and unsupported markers are required.
- **OCR is not visual understanding.** OCR text may be incomplete or incorrect. CLIP image embeddings provide separate visual retrieval but do not guarantee semantic correctness.
- **Model downloads can be large.** Initial model loading should be lazy and may require network access. The application should provide clear errors if models are unavailable.
- **Embedded Qdrant can use significant disk and memory.** Collection and payload size should be monitored.
- **PostgreSQL is optional.** The JSON fallback must be tested as a first-class backend, not treated as a best-effort mode.
- **Existing uncommitted changes may conflict.** The implementation must merge carefully and verify the final diff.

### 19.2 Limitations

- No video ingestion.
- No hosted extraction service or paid API.
- No hybrid retrieval or BM25.
- No reranking or RRF.
- No advanced multi-query retrieval.
- No OCR of every PDF page.
- No complete extraction of arbitrary SmartArt, notes, or embedded objects.
- No visual-language answer generation in the initial phase.
- No direct comparison between BGE and CLIP vectors.

### 19.3 Unresolved Decisions Requiring Approval Before Implementation

The following decisions are intentionally left configurable:

- Exact initial chunk size and overlap after benchmark evaluation.
- Exact file, page, slide, OCR, and extracted-text limits.
- Whether to retain legacy FastEmbed as a compatibility dependency or remove it after migration.
- Whether PostgreSQL RAG models should live in `backend/models/rag.py` or in `backend/rag/storage/`.
- Whether existing API schemas should be extended in place or add separate multimodal endpoints.
- Whether Tesseract is installed in the development environment and which language packs are available.
- Whether model weights should be preloaded into a repository-local cache or downloaded lazily.
- Whether table extraction should prefer pdfplumber exclusively or retain Camelot as a fallback.

These decisions should be resolved with measured behavior rather than guessed. The architecture remains valid regardless of the final choices because interfaces and configuration are explicit.
