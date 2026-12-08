import { useRef, useState } from 'react';
import { useChat } from '../hooks/useChat';
import {
  Sidebar,
  Topbar,
  ChatContainer,
  Composer,
  ErrorBanner,
} from '../components';
import { useChatHistory } from '../hooks/useChatHistory';

export function ChatPage() {
  const {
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
    uploadDocuments,
    removeDocument,
    stopGeneration,
    clearChat,
    loadChat,
    clearError,
    clearDocumentsError,
  } = useChat();
  const chatHistory = useChatHistory();

  const [draft, setDraft] = useState('');
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const handleSubmit = () => {
    const text = draft.trim();
    if (!text || loading) return;
    setDraft('');
    void sendMessage(text).then(chatHistory.refreshSessions);
    inputRef.current?.focus();
  };

  const handleNewChat = async () => {
    if (chatHistory.loading) return;
    if (chatHistory.databaseConfigured) {
      const newSession = await chatHistory.createSession();
      if (!newSession) return;
      clearChat(newSession.session_id);
    } else {
      clearChat();
    }
    inputRef.current?.focus();
  };

  const handleDeleteChat = async (deletedSessionId: string) => {
    const deleted = await chatHistory.removeSession(deletedSessionId);
    if (deleted && deletedSessionId === sessionId) {
      clearChat();
      await handleNewChat();
    }
  };

  const handleSelectSuggestion = (prompt: string) => {
    void sendMessage(prompt).then(chatHistory.refreshSessions);
  };

  return (
    <div className="research-shell">
      <Sidebar
        onNewChat={() => void handleNewChat()}
        sessions={chatHistory.sessions}
        activeSessionId={sessionId}
        databaseConfigured={chatHistory.databaseConfigured}
        historyLoading={chatHistory.loading}
        historyError={chatHistory.error}
        onSelectChat={(sessionId) => void loadChat(sessionId)}
        onDeleteChat={(sessionId) => void handleDeleteChat(sessionId)}
        onToggleSaved={(sessionId, isSaved) =>
          void chatHistory.toggleSaved(sessionId, isSaved)
        }
      />
      <main className="research-main">
        <Topbar />
        <ChatContainer
          messages={messages}
          loading={loading}
          activity={activity}
          error={error}
          onClearError={clearError}
          onSelectSuggestion={handleSelectSuggestion}
        />
        {messages.length === 0 && error && (
          <ErrorBanner
            message={error}
            onDismiss={clearError}
            className="composer-error"
          />
        )}
        <Composer
          draft={draft}
          setDraft={setDraft}
          onSubmit={handleSubmit}
          loading={loading}
          onStop={stopGeneration}
          inputRef={inputRef}
          documents={documents}
          documentsLoaded={documentsLoaded}
          documentsUploading={documentsUploading}
          documentsError={documentsError}
          onUploadDocuments={uploadDocuments}
          onRemoveDocument={removeDocument}
          onClearDocumentsError={clearDocumentsError}
        />
      </main>
    </div>
  );
}

export default ChatPage;
