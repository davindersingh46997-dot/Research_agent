import { useCallback, useEffect, useState } from 'react';
import { checkChatHealth } from '../services/chatApi';
import {
  createChatSession,
  deleteChatSession,
  listChatSessions,
  setChatSessionSaved,
} from '../services/chatHistoryApi';
import type { ChatSessionSummary } from '../types/chat';

export function useChatHistory() {
  const [sessions, setSessions] = useState<ChatSessionSummary[]>([]);
  const [databaseConfigured, setDatabaseConfigured] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refreshSessions = useCallback(async () => {
    if (!databaseConfigured) return;
    try {
      const loadedSessions = await listChatSessions();
      setSessions(loadedSessions);
      setError(null);
    } catch (err: unknown) {
      setError(
        err instanceof Error ? err.message : 'Unable to load chat history.',
      );
    }
  }, [databaseConfigured]);

  useEffect(() => {
    let active = true;
    void checkChatHealth()
      .then(async (health) => {
        if (!active) return;
        const configured = health.databaseConfigured === true;
        setDatabaseConfigured(configured);
        if (configured) {
          const loadedSessions = await listChatSessions();
          if (active) setSessions(loadedSessions);
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setError(
            err instanceof Error ? err.message : 'Unable to load chat history.',
          );
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, []);

  const createSession = useCallback(async () => {
    if (!databaseConfigured) return null;
    try {
      const session = await createChatSession();
      setSessions((current) => [session, ...current]);
      setError(null);
      return session;
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Unable to create a chat.');
      return null;
    }
  }, [databaseConfigured]);

  const removeSession = useCallback(async (sessionId: string) => {
    try {
      await deleteChatSession(sessionId);
      setSessions((current) =>
        current.filter((session) => session.session_id !== sessionId),
      );
      setError(null);
      return true;
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Unable to delete this chat.');
      return false;
    }
  }, []);

  const toggleSaved = useCallback(
    async (sessionId: string, isSaved: boolean) => {
      try {
        const updated = await setChatSessionSaved(sessionId, isSaved);
        setSessions((current) =>
          current.map((session) =>
            session.session_id === sessionId ? updated : session,
          ),
        );
        setError(null);
      } catch (err: unknown) {
        setError(
          err instanceof Error ? err.message : 'Unable to update this saved chat.',
        );
      }
    },
    [],
  );

  return {
    sessions,
    databaseConfigured,
    loading,
    error,
    createSession,
    removeSession,
    toggleSaved,
    refreshSessions,
  };
}
