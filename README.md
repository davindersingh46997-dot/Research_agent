# Research Agent Chat Application

An AI chat application featuring a FastAPI backend connected to an OpenRouter chat model and a React + TypeScript frontend. NeMo Guardrails limits chat requests to research and current-affairs topics, while the LangGraph agent creates a short internal outline for complex requests and uses Tavily web search when current or externally sourced information is needed. Langfuse records request traces, graph/model/tool observations, and execution metrics. The UI shows high-level activity states, not the agent's private reasoning or outline.

---

## 🏗️ Architecture

```
Research_agent/
├── .env                       # API keys and model configuration
├── backend/                   # FastAPI backend
│   ├── api/
│   │   ├── chat.py            # Chat, history CRUD, and health API routes
│   │   └── rag.py             # Document ingestion and retrieval API routes
│   ├── guardrails/            # NeMo Guardrails input-scope policy
│   ├── core/
│   │   ├── config.py          # Pydantic settings loaded from the root .env
│   │   ├── database.py        # PostgreSQL configuration and SQLAlchemy sessions
│   │   └── memory.py          # Per-session short-term chat memory
│   ├── models/
│   │   ├── __init__.py
│   │   ├── chat_history.py    # PostgreSQL chat sessions and messages
│   │   └── chat_model.py      # OpenRouter model integration
│   ├── services/
│   │   ├── chat_history.py    # Chat-session and transcript CRUD
│   │   └── rag.py             # Compatibility adapter for the multimodal RAG pipeline
│   ├── tests/
│   │   └── test_chat.py       # Backend unit tests
│   ├── main.py                # FastAPI server exposing /api/chat & /api/chat/health
│   └── requirements.txt       # Python dependencies
├── frontend/                  # React + Vite frontend
│   ├── src/
│   │   ├── components/
│   │   │   └── ChatWindow.tsx # Chat interface, input area, and message thread
│   │   ├── hooks/
│   │   │   ├── useChat.ts     # Chat state management hook
│   │   │   └── useChatHistory.ts # Saved-session state management
│   │   ├── rag/                   # PDF, PPTX, image, IR, embeddings, Qdrant, and retrieval
│   │   ├── ingestion/
│   │   ├── embeddings/
│   │   ├── vector_store/
│   │   ├── retrieval/
│   │   └── storage/
│   ├── services/
│   │   │   ├── chatApi.ts     # API client communicating with backend
│   │   │   └── chatHistoryApi.ts # Chat-history CRUD API client
│   │   └── types/
│   │       └── chat.ts        # Chat TypeScript interfaces
│   └── vite.config.ts         # Vite proxy forwarding /api to backend:8000
└── README.md
```

---

## 🚀 Getting Started

### 1. Environment Configuration

The backend requires Python 3.11 or newer for the current Langfuse Python SDK.

In the project root, configure the OpenRouter credentials and model:

```env
OPENROUTER_API_KEY=your_openrouter_api_key
OPENROUTER_MODEL=your_openrouter_model_id
TAVILY_API_KEY=your_tavily_api_key
LANGFUSE_PUBLIC_KEY=your_langfuse_public_key
LANGFUSE_SECRET_KEY=your_langfuse_secret_key
LANGFUSE_BASE_URL=https://cloud.langfuse.com
LANGFUSE_CAPTURE_CONTENT=true
DATABASE_URL=postgresql+psycopg2://postgres:your_password@localhost:5432/research_agent
```

For EU, US, Japan, or self-hosted Langfuse, set `LANGFUSE_BASE_URL` to the URL for your project. Tracing is disabled unless both Langfuse keys are configured. `LANGFUSE_CAPTURE_CONTENT` defaults to `true` so user messages and model responses are available in traces; this also records other observation inputs and outputs, including search content. Set it to `false` to redact observation inputs, outputs, and error messages while retaining metadata, timings, counts, token usage, failure types, and statuses. Never put credentials into prompts or metadata.

Create a local PostgreSQL database named `research_agent` (or update the database name in `DATABASE_URL`). The API creates its chat-session and message tables at startup when `DATABASE_URL` is set. Chat history is disabled when it is unset; configure it to create new chat records, revisit previous chats, save chats, and delete them. The SQLAlchemy ORM handles the database operations; no separate raw SQL files are needed.

### 2. Install Backend Dependencies and Start the API

```bash
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --port 8000 --reload
```

The backend API will be running at `http://127.0.0.1:8000`.

- Chat endpoint: `POST /api/chat`
- Health check: `GET /api/chat/health`
- Chat history: `GET/POST /api/chat/sessions`, `GET/PATCH/DELETE /api/chat/sessions/{session_id}`
- RAG endpoints: `POST /api/rag/documents`, `GET /api/rag/documents`, `DELETE /api/rag/documents/{id}`, `POST /api/rag/query`, `POST /api/rag/images/query`, and `POST /api/rag/tables/query`

### Local document RAG

Upload one or more PDF, PPTX, PNG, JPG, or JPEG files to `POST /api/rag/documents` as multipart form-data using the `files` field. The backend stores originals and extracted assets under `.cache/rag/`, normalizes extractor output into a versioned IR, creates content-aware chunks, and indexes vectors in an embedded local Qdrant collection. Uploads are limited to 10 files, 15 MB per file, and 30 MB total. Password-protected PDFs, unreadable files, and unsupported formats are rejected.

Text chunks use local `BAAI/bge-small-en-v1.5` embeddings (384 dimensions), while actual images use CLIP ViT-B/32 embeddings (512 dimensions). The two vector spaces are searched independently. The embedding models are downloaded on first use into `.cache/rag/embedding_models` and run locally thereafter. Query text with `POST /api/rag/query`, for example `{"query":"What are the report's main findings?","top_k":5}`. Query images with `POST /api/rag/images/query`, for example `{"query":"system architecture diagram","top_k":5}`. Text responses include generated answers and cited passages; image responses include source documents and asset paths.

PDF extraction uses PyMuPDF for native text and assets, pdfplumber for tables, and selective Tesseract OCR for low-text pages. PPTX extraction uses python-pptx for slide text, tables, images, and available chart data. Standalone images use Pillow and optional Tesseract OCR; OCR text is indexed separately from the image embedding. Extraction limitations are retained as warnings rather than silently discarded.

Metadata is stored in PostgreSQL when `DATABASE_URL` is configured and in filesystem JSON when it is not. Qdrant stores vectors and payloads only. Set `RAG_STORAGE_ROOT`, `RAG_TEXT_BATCH_SIZE`, `RAG_IMAGE_BATCH_SIZE`, `RAG_TEXT_TARGET_WORDS`, `RAG_TEXT_OVERLAP_WORDS`, and `RAG_TESSERACT_CMD` to override local defaults. Tesseract must be installed on the host or configured through `RAG_TESSERACT_CMD`.

Search extracted tables with `POST /api/rag/tables/query`, for example `{"identity":"Revenue","attribute":"Year","value":"2024"}`. At least one of `identity`, `attribute`, or `value` is required; provided filters use case-insensitive exact matching and return complete matching rows with their source locations.

### Langfuse Traces

Each chat endpoint request with a valid body creates a `research-agent.request` trace. Its request-validation and graph-execution spans contain LangChain/LangGraph callback observations, including node runs and model generations. Tavily search request invocations and NeMo guardrail checks are separately observable. Request metadata keeps distinct counters for incoming user requests, LLM invocations/responses, tool invocations, Tavily searches/results, external network-request attempts, tokens, latency, and failures. Provider-internal HTTP retries are reflected in latency and errors but may not be individually exposed by the provider SDK. LangChain reports token usage and model cost when the provider returns usage/pricing data; otherwise cost and unavailable usage are left unset.

Open the Langfuse project **Traces** view and filter by the `research-agent` tag or session ID. Aggregated counters are stored on each request trace for use in Langfuse analytics. The FastAPI lifespan flushes and shuts down the shared client.

### Multi-hop web research

For complex requests, the agent decomposes the prompt into 2-5 standalone research questions and searches each question independently. It screens each first result set for prompt-injection content, then asks the model for one targeted follow-up query per question before synthesis. For simpler requests, it searches the initial query and up to two follow-ups. Unsafe result sets are rejected before follow-up planning or answer generation. Results are deduplicated by URL and the answer is instructed to compare sources, cite them, and call out disagreements.

The UI shows source-quality and overall evidence-confidence scores. These are heuristics based on URL/domain signals, result details, distinct domains, and query coverage; they do not prove a page is genuine or that a claim is true. Treat the scores as triage signals and inspect cited sources for high-impact decisions.

### 3. Start the Frontend

In a separate terminal:

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000` in your browser. Vite forwards `/api/chat` requests to FastAPI, which streams OpenRouter response chunks to the chat UI using Server-Sent Events.

---

## 🧪 Testing

Run backend unit tests:

```bash
.\venv\Scripts\python.exe -m unittest discover -s backend/tests -v
```

The backend keeps the last five user/assistant messages in process memory for active chats and saves completed exchanges and RAG answers in PostgreSQL when configured. Saved chat records and their transcripts survive backend restarts. The unit tests mock model and search calls. Configure `TAVILY_API_KEY` to enable web search. To make a live OpenRouter smoke request, set `RUN_OPENROUTER_INTEGRATION_TESTS=1` before running the test suite.
