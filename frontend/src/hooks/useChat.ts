import { useState, useCallback, useEffect, useRef } from 'react';
import { streamChatMessage } from '../services/chatApi';
import {
  deleteRAGDocument,
  listRAGDocuments,
  queryRAGDocuments,
  uploadRAGDocuments,
} from '../services/ragApi';
import { getChatSession } from '../services/chatHistoryApi';
import type {
  ChatActivity,
  ChatMessage,
  RAGDocument,
  StoredChatMessage,
} from '../types/chat';

function createId() {
  return globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export function useChat() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [sessionId, setSessionId] = useState<string>(createId);
  const [loading, setLoading] = useState(false);
  const [activity, setActivity] = useState<ChatActivity | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [documents, setDocuments] = useState<RAGDocument[]>([]);
  const [documentsLoaded, setDocumentsLoaded] = useState(false);
  const [documentsUploading, setDocumentsUploading] = useState(false);
  const [documentsError, setDocumentsError] = useState<string | null>(null);
  const requestController = useRef<AbortController | null>(null);
  const sessionLoadVersion = useRef(0);

  useEffect(() => () => requestController.current?.abort(), []);

  useEffect(() => {
    let active = true;
    void listRAGDocuments()
      .then((loadedDocuments) => {
        if (active) setDocuments(loadedDocuments);
      })
      .catch((err: unknown) => {
        if (active) {
          setDocumentsError(
            err instanceof Error
              ? err.message
              : 'Unable to load indexed documents.',
          );
        }
      })
      .finally(() => {
        if (active) setDocumentsLoaded(true);
      });

    return () => {
      active = false;
    };
  }, []);

  const sendMessage = useCallback(async (content: string) => {
    const text = content.trim();
    if (!text || requestController.current) return;
    if (!documentsLoaded) {
      setError('Loading indexed documents. Please try again in a moment.');
      return;
    }

    setError(null);
    const controller = new AbortController();
    requestController.current = controller;

    const userMessage: ChatMessage = {
      id: createId(),
      role: 'user',
      content: text,
      timestamp: new Date(),
    };
    const assistantId = createId();

    setMessages((prev) => [
      ...prev,
      userMessage,
      {
        id: assistantId,
        role: 'assistant',
        content: '',
        timestamp: new Date(),
      },
    ]);
    setLoading(true);
    setActivity('thinking');

    try {
      if (documents.length > 0) {
        const result = await queryRAGDocuments(
          text,
          sessionId,
          controller.signal,
        );
        setMessages((prev) =>
          prev.map((message) =>
            message.id === assistantId
              ? {
                  ...message,
                  content: result.answer,
                  model: 'Document RAG',
                  document_sources: result.sources,
                }
              : message,
          ),
        );
        return;
      }

      const data = await streamChatMessage(
        text,
        sessionId,
        (chunk) => {
          setMessages((prev) =>
            prev.map((message) =>
              message.id === assistantId
                ? { ...message, content: message.content + chunk }
                : message,
            ),
          );
        },
        controller.signal,
        setActivity,
        (sources, confidenceScore, confidenceNote) => {
          setMessages((prev) =>
            prev.map((message) =>
              message.id === assistantId
                ? {
                    ...message,
                    sources,
                    confidence_score: confidenceScore,
                    confidence_note: confidenceNote,
                  }
                : message,
            ),
          );
        },
      );

      setMessages((prev) =>
        prev.map((message) =>
          message.id === assistantId
            ? {
                ...message,
                content: data.response,
                model: data.model,
                sources: data.sources || message.sources,
                confidence_score:
                  data.confidence_score ?? message.confidence_score,
                confidence_note: data.confidence_note ?? message.confidence_note,
              }
            : message,
        ),
      );
      if (data.session_id) setSessionId(data.session_id);
    } catch (err: unknown) {
      if (controller.signal.aborted) {
        setMessages((prev) =>
          prev.filter(
            (message) => message.id !== assistantId || message.content.length > 0,
          ),
        );
      } else {
        setMessages((prev) =>
          prev.filter(
            (message) => message.id !== assistantId || message.content.length > 0,
          ),
        );
        setError(
          err instanceof Error
            ? err.message
            : 'Failed to generate response from model.',
        );
      }
    } finally {
      if (requestController.current === controller) {
        requestController.current = null;
        setLoading(false);
        setActivity(null);
      }
    }
  }, [documents.length, documentsLoaded, sessionId]);

  const clearChat = useCallback((nextSessionId?: string) => {
    sessionLoadVersion.current += 1;
    requestController.current?.abort();
    requestController.current = null;
    setMessages([]);
    setError(null);
    setLoading(false);
    setActivity(null);
    setSessionId(nextSessionId || createId());
  }, []);

  const loadChat = useCallback(async (nextSessionId: string) => {
    const loadVersion = ++sessionLoadVersion.current;
    requestController.current?.abort();
    requestController.current = null;
    setLoading(false);
    setActivity(null);
    setError(null);
    try {
      const session = await getChatSession(nextSessionId);
      if (loadVersion !== sessionLoadVersion.current) return;
      setSessionId(session.session_id);
      setMessages(session.messages.map(toChatMessage));
    } catch (err: unknown) {
      if (loadVersion === sessionLoadVersion.current) {
        setError(err instanceof Error ? err.message : 'Unable to load this chat.');
      }
    }
  }, []);

  const stopGeneration = useCallback(() => {
    requestController.current?.abort();
  }, []);

  const clearError = useCallback(() => {
    setError(null);
  }, []);

  const uploadDocuments = useCallback(async (files: File[]) => {
    if (files.length === 0 || documentsUploading) return;
    setDocumentsError(null);
    setDocumentsUploading(true);
    try {
      const uploadedDocuments = await uploadRAGDocuments(files);
      setDocuments((currentDocuments) => [
        ...uploadedDocuments,
        ...currentDocuments.filter(
          (existing) =>
            !uploadedDocuments.some((uploaded) => uploaded.id === existing.id),
        ),
      ]);
    } catch (err: unknown) {
      setDocumentsError(
        err instanceof Error ? err.message : 'Unable to upload documents.',
      );
    } finally {
      setDocumentsUploading(false);
    }
  }, [documentsUploading]);

  const removeDocument = useCallback(async (documentId: string) => {
    setDocumentsError(null);
    try {
      await deleteRAGDocument(documentId);
      setDocuments((currentDocuments) =>
        currentDocuments.filter((document) => document.id !== documentId),
      );
    } catch (err: unknown) {
      setDocumentsError(
        err instanceof Error ? err.message : 'Unable to remove document.',
      );
    }
  }, []);

  const clearDocumentsError = useCallback(() => {
    setDocumentsError(null);
  }, []);

  return {
    messages,
    sessionId,
    loading,
    activity,
    error,
    documents,
    documentsLoaded,
    documentsUploading,
    documentsError,
    sendMessage,
    loadChat,
    uploadDocuments,
    removeDocument,
    stopGeneration,
    clearChat,
    clearError,
    clearDocumentsError,
  };
}

function toChatMessage(message: StoredChatMessage): ChatMessage {
  return {
    id: String(message.id),
    role: message.role,
    content: message.content,
    timestamp: new Date(message.created_at),
    ...(message.model ? { model: message.model } : {}),
    ...(message.sources ? { sources: message.sources } : {}),
    ...(message.document_sources
      ? { document_sources: message.document_sources }
      : {}),
    ...(message.confidence_score != null
      ? { confidence_score: message.confidence_score }
      : {}),
    ...(message.confidence_note
      ? { confidence_note: message.confidence_note }
      : {}),
  };
}
