import type { RAGDocument, RAGQueryResponse, RAGSource } from '../types/chat';

function isRAGDocument(value: unknown): value is RAGDocument {
  if (typeof value !== 'object' || value === null) return false;
  const document = value as Record<string, unknown>;
  return (
    typeof document.id === 'string' &&
    typeof document.filename === 'string' &&
    typeof document.file_type === 'string' &&
    typeof document.size_bytes === 'number' &&
    typeof document.chunk_count === 'number' &&
    typeof document.created_at === 'string'
  );
}

function isRAGSource(value: unknown): value is RAGSource {
  if (typeof value !== 'object' || value === null) return false;
  const source = value as Record<string, unknown>;
  return (
    typeof source.source_id === 'string' &&
    typeof source.document_id === 'string' &&
    typeof source.filename === 'string' &&
    (typeof source.page_number === 'number' || source.page_number === null) &&
    typeof source.text === 'string' &&
    typeof source.retrieval_score === 'number'
  );
}

async function readError(response: Response, action: string): Promise<string> {
  const data: unknown = await response.json().catch(() => null);
  if (
    typeof data === 'object' &&
    data !== null &&
    'detail' in data &&
    typeof data.detail === 'string'
  ) {
    return data.detail;
  }
  return `${action} failed with status ${response.status}.`;
}

export async function listRAGDocuments(): Promise<RAGDocument[]> {
  const response = await fetch('/api/rag/documents');
  if (!response.ok) {
    throw new Error(await readError(response, 'Loading documents'));
  }

  const data: unknown = await response.json();
  if (
    typeof data !== 'object' ||
    data === null ||
    !('documents' in data) ||
    !Array.isArray(data.documents) ||
    !data.documents.every(isRAGDocument)
  ) {
    throw new Error('RAG service returned an invalid document list.');
  }
  return data.documents;
}

export async function uploadRAGDocuments(
  files: File[],
): Promise<RAGDocument[]> {
  const formData = new FormData();
  files.forEach((file) => formData.append('files', file));

  const response = await fetch('/api/rag/documents', {
    method: 'POST',
    body: formData,
  });
  if (!response.ok) {
    throw new Error(await readError(response, 'Uploading documents'));
  }

  const data: unknown = await response.json();
  if (
    typeof data !== 'object' ||
    data === null ||
    !('documents' in data) ||
    !Array.isArray(data.documents) ||
    !data.documents.every(isRAGDocument)
  ) {
    throw new Error('RAG service returned an invalid upload response.');
  }
  return data.documents;
}

export async function deleteRAGDocument(documentId: string): Promise<void> {
  const response = await fetch(
    `/api/rag/documents/${encodeURIComponent(documentId)}`,
    { method: 'DELETE' },
  );
  if (!response.ok) {
    throw new Error(await readError(response, 'Removing document'));
  }
}

export async function queryRAGDocuments(
  query: string,
  sessionId: string,
  signal?: AbortSignal,
): Promise<RAGQueryResponse> {
  const response = await fetch('/api/rag/query', {
    method: 'POST',
    signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, session_id: sessionId, top_k: 5 }),
  });
  if (!response.ok) {
    throw new Error(await readError(response, 'Searching documents'));
  }

  const data: unknown = await response.json();
  if (
    typeof data !== 'object' ||
    data === null ||
    !('answer' in data) ||
    typeof data.answer !== 'string' ||
    !('sources' in data) ||
    !Array.isArray(data.sources) ||
    !data.sources.every(isRAGSource)
  ) {
    throw new Error('RAG service returned an invalid answer.');
  }
  return { answer: data.answer, sources: data.sources };
}
