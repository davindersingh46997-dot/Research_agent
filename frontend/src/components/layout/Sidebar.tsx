import {
  Bookmark,
  Bot,
  KeyRound,
  Loader2,
  MessageSquare,
  Plus,
  ShieldCheck,
  Trash2,
} from 'lucide-react';
import type { ChatSessionSummary } from '../../types/chat';

interface SidebarProps {
  onNewChat: () => void;
  sessions: ChatSessionSummary[];
  activeSessionId: string;
  databaseConfigured: boolean;
  historyLoading: boolean;
  historyError: string | null;
  onSelectChat: (sessionId: string) => void;
  onDeleteChat: (sessionId: string) => void;
  onToggleSaved: (sessionId: string, isSaved: boolean) => void;
}

export function Sidebar({
  onNewChat,
  sessions,
  activeSessionId,
  databaseConfigured,
  historyLoading,
  historyError,
  onSelectChat,
  onDeleteChat,
  onToggleSaved,
}: SidebarProps) {
  return (
    <aside className="research-sidebar">
      {/* Brand Header */}
      <a className="brand-lockup" href="/" aria-label="Research Agent Home">
        <div className="brand-symbol">
          <Bot size={20} strokeWidth={2.2} />
        </div>
        <div className="brand-info">
          <span className="brand-name">
            Research<strong>Agent</strong>
          </span>
          <span className="brand-tag">OpenRouter · LangGraph</span>
        </div>
      </a>

      {/* New Research Button */}
      <button
        className="new-research-button"
        type="button"
        onClick={onNewChat}
        disabled={historyLoading}
        title={historyLoading ? 'Loading chat history...' : 'Start a new research session'}
      >
        <Plus size={16} strokeWidth={2.5} />
        <span>New Research</span>
        <kbd className="shortcut-badge">⌘ N</kbd>
      </button>

      <div className="sidebar-rule" />

      <section className="chat-history-section" aria-label="Chat history">
        <div className="sidebar-section-header">
          <span className="sidebar-label">YOUR CHATS</span>
        </div>
        {historyLoading && (
          <p className="chat-history-status">
            <Loader2 size={13} className="chat-history-spinner" />
            Loading chats...
          </p>
        )}
        {!historyLoading && !databaseConfigured && (
          <p className="chat-history-status">
            Configure DATABASE_URL to save and revisit chats.
          </p>
        )}
        {historyError && (
          <p className="chat-history-error" role="alert">
            {historyError}
          </p>
        )}
        {databaseConfigured && !historyLoading && sessions.length === 0 && (
          <p className="chat-history-status">Your saved chats will appear here.</p>
        )}
        <div className="chat-history-list">
          {sessions.map((session) => (
            <div
              className={`chat-history-item ${
                session.session_id === activeSessionId ? 'chat-history-active' : ''
              }`}
              key={session.session_id}
            >
              <button
                className="chat-history-open"
                type="button"
                onClick={() => onSelectChat(session.session_id)}
                title={session.title}
              >
                <MessageSquare size={14} />
                <span>{session.title}</span>
              </button>
              <button
                className={`chat-history-action ${
                  session.is_saved ? 'chat-history-saved' : ''
                }`}
                type="button"
                onClick={() =>
                  onToggleSaved(session.session_id, !session.is_saved)
                }
                aria-label={session.is_saved ? 'Unsave chat' : 'Save chat'}
                title={session.is_saved ? 'Unsave chat' : 'Save chat'}
              >
                <Bookmark size={14} fill={session.is_saved ? 'currentColor' : 'none'} />
              </button>
              <button
                className="chat-history-action chat-history-delete"
                type="button"
                onClick={() => {
                  if (window.confirm(`Delete "${session.title}"?`)) {
                    onDeleteChat(session.session_id);
                  }
                }}
                aria-label="Delete chat"
                title="Delete chat"
              >
                <Trash2 size={14} />
              </button>
            </div>
          ))}
        </div>
      </section>

      {/* Workspace Navigation */}
      <div className="sidebar-section-header">
        <span className="sidebar-label">ACTIVE WORKSPACE</span>
      </div>

      <div className="workspace-item workspace-current">
        <MessageSquare size={16} className="workspace-icon" />
        <span className="workspace-title">Research Workspace</span>
        <span className="live-beacon">
          <span className="live-beacon-ring" />
          <span className="live-beacon-core" />
        </span>
      </div>

      <div className="sidebar-spacer" />

      {/* Security & Routing Notice */}
      <div className="memory-notice">
        <div className="memory-icon">
          <ShieldCheck size={16} />
        </div>
        <div>
          <div className="memory-title">
            <strong>NeMo Guardrails Active</strong>
          </div>
          <p>
            Prompts and web content are dynamically verified against prompt injection and jailbreaks.
          </p>
        </div>
      </div>

      {/* Footer Info */}
      <div className="sidebar-footer">
        <div className="footer-status-pill">
          <KeyRound size={12} className="footer-key-icon" />
          <span>API Key Configured in .env</span>
        </div>
      </div>
    </aside>
  );
}
