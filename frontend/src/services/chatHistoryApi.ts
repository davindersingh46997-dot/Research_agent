import type {
  ChatSessionDetails,
  ChatSessionSummary,
  RAGSource,
  SourceItem,
  StoredChatMessage,
} from '../types/chat';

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

function isChatSessionSummary(value: unknown): value is ChatSessionSummary {
  if (typeof value !== 'object' || value === null) return false;
  const session = value as Record<string, unknown>;
  return (
    typeof session.session_id === 'string' &&
    typeof session.title === 'string' &&
    typeof session.is_saved === 'boolean' &&
    typeof session.created_at === 'string' &&
    typeof session.updated_at === 'string'
  );
}

function isSourceItem(value: unknown): value is SourceItem {
  if (typeof value !== 'object' || value === null) return false;
  const source = value as Record<string, unknown>;
  return (
    typeof source.title === 'string' &&
    typeof source.url === 'string' &&
    (source.snippet === undefined || typeof source.snippet === 'string') &&
    typeof source.quality_score === 'number' &&
    Number.isInteger(source.quality_score) &&
    source.quality_score >= 0 &&
    source.quality_score <= 100 &&
    Array.isArray(source.matched_queries) &&
    source.matched_queries.every((query) => typeof query === 'string')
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

function isStoredChatMessage(value: unknown): value is StoredChatMessage {
  if (typeof value !== 'object' || value === null) return false;
  const message = value as Record<string, unknown>;
  return (
    typeof message.id === 'number' &&
    Number.isInteger(message.id) &&
    (message.role === 'user' || message.role === 'assistant') &&
    typeof message.content === 'string' &&
    (message.model === undefined ||
      message.model === null ||
      typeof message.model === 'string') &&
    (message.sources === undefined ||
      message.sources === null ||
      (Array.isArray(message.sources) && message.sources.every(isSourceItem))) &&
    (message.document_sources === undefined ||
      message.document_sources === null ||
      (Array.isArray(message.document_sources) &&
        message.document_sources.every(isRAGSource))) &&
    (message.confidence_score === undefined ||
      message.confidence_score === null ||
      typeof message.confidence_score === 'number') &&
    (message.confidence_note === undefined ||
      message.confidence_note === null ||
      typeof message.confidence_note === 'string') &&
    typeof message.created_at === 'string'
  );
}

function isChatSessionDetails(value: unknown): value is ChatSessionDetails {
  return (
    isChatSessionSummary(value) &&
    'messages' in value &&
    Array.isArray(value.messages) &&
    value.messages.every(isStoredChatMessage)
  );
}

export async function listChatSessions(): Promise<ChatSessionSummary[]> {
  const response = await fetch('/api/chat/sessions');
  if (!response.ok) {
    throw new Error(await readError(response, 'Loading chat history'));
  }

  const data: unknown = await response.json();
  if (!Array.isArray(data) || !data.every(isChatSessionSummary)) {
    throw new Error('Chat service returned an invalid chat history.');
  }
  return data;
}

export async function createChatSession(): Promise<ChatSessionSummary> {
  const response = await fetch('/api/chat/sessions', { method: 'POST' });
  if (!response.ok) {
    throw new Error(await readError(response, 'Creating a chat'));
  }

  const data: unknown = await response.json();
  if (!isChatSessionSummary(data)) {
    throw new Error('Chat service returned an invalid new chat.');
  }
  return data;
}

export async function getChatSession(
  sessionId: string,
): Promise<ChatSessionDetails> {
  const response = await fetch(
    `/api/chat/sessions/${encodeURIComponent(sessionId)}`,
  );
  if (!response.ok) {
    throw new Error(await readError(response, 'Loading chat'));
  }

  const data: unknown = await response.json();
  if (!isChatSessionDetails(data)) {
    throw new Error('Chat service returned an invalid saved chat.');
  }
  return data;
}

export async function setChatSessionSaved(
  sessionId: string,
  isSaved: boolean,
): Promise<ChatSessionSummary> {
  const response = await fetch(
    `/api/chat/sessions/${encodeURIComponent(sessionId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ is_saved: isSaved }),
    },
  );
  if (!response.ok) {
    throw new Error(await readError(response, 'Updating saved chat'));
  }

  const data: unknown = await response.json();
  if (!isChatSessionSummary(data)) {
    throw new Error('Chat service returned an invalid updated chat.');
  }
  return data;
}

export async function deleteChatSession(sessionId: string): Promise<void> {
  const response = await fetch(
    `/api/chat/sessions/${encodeURIComponent(sessionId)}`,
    { method: 'DELETE' },
  );
  if (!response.ok) {
    throw new Error(await readError(response, 'Deleting chat'));
  }
}
