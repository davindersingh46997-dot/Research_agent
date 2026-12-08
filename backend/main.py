from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.api.chat import router as chat_router
from backend.api.rag import router as rag_router
from backend.core.database import initialize_database
from backend.core.observability import initialize_langfuse, shutdown_langfuse


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_langfuse()
    try:
        initialize_database()
        yield
    finally:
        shutdown_langfuse()

app = FastAPI(
    title="Research Agent API",
    description="Backend API for autonomous evidence-grounded research powered by OpenRouter and LangGraph.",
    version="1.0.0",
    lifespan=lifespan,
)

# Enable CORS for local dev and cross-origin client apps
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat_router)
app.include_router(rag_router)
