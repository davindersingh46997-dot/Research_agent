export interface SourceItem {
  title: string;
  url: string;
  snippet?: string;
  quality_score: number;
  matched_queries: string[];
}

export interface RAGDocument {
  id: string;
  filename: string;
  file_type: string;
  size_bytes: number;
  chunk_count: number;
  created_at: string;
}

export interface RAGSource {
  source_id: string;
  document_id: string;
  filename: string;
  page_number: number | null;
  text: string;
  retrieval_score: number;
}

export interface RAGQueryResponse {
  answer: string;
  sources: RAGSource[];
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: Date;
  model?: string;
  sources?: SourceItem[];
  document_sources?: RAGSource[];
  confidence_score?: number;
  confidence_note?: string;
}

export interface ChatSessionSummary {
  session_id: string;
  title: string;
  is_saved: boolean;
  created_at: string;
  updated_at: string;
}

export interface StoredChatMessage {
  id: number;
  role: 'user' | 'assistant';
  content: string;
  model?: string | null;
  sources?: SourceItem[] | null;
  document_sources?: RAGSource[] | null;
  confidence_score?: number | null;
  confidence_note?: string | null;
  created_at: string;
}

export interface ChatSessionDetails extends ChatSessionSummary {
  messages: StoredChatMessage[];
}

export interface ChatRequest {
  message: string;
  session_id?: string;
}

export interface ChatResponse {
  response: string;
  session_id?: string;
  model: string;
  sources?: SourceItem[];
  confidence_score?: number;
  confidence_note?: string;
}

export type ChatActivity = 'planning' | 'searching' | 'thinking';

export type ChatStreamEvent =
  | { type: 'chunk'; content: string }
  | { type: 'activity'; activity: ChatActivity }
  | {
      type: 'sources';
      sources: SourceItem[];
      confidence_score: number;
      confidence_note: string;
    }
  | { type: 'done'; session_id: string; model: string }
  | { type: 'error'; detail: string };

export interface HealthStatus {
  status: string;
  model: string;
  tokenConfigured: boolean;
  searchConfigured?: boolean;
  databaseConfigured?: boolean;
}
