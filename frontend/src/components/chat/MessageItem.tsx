import { useState } from 'react';
import {
  Bot,
  Check,
  Copy,
  ExternalLink,
  FileText,
  Globe,
  User,
} from 'lucide-react';
import type { ChatMessage } from '../../types/chat';
import { MarkdownContent } from './MarkdownContent';

interface MessageItemProps {
  message: ChatMessage;
}

export function MessageItem({ message }: MessageItemProps) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    await navigator.clipboard.writeText(message.content);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  if (message.role === 'user') {
    return (
      <section className="conversation-turn">
        <div className="user-query">
          <span className="user-avatar" title="You">
            <User size={15} />
          </span>
          <p>{message.content}</p>
        </div>
      </section>
    );
  }

  return (
    <section className="conversation-turn">
      <div className="assistant-answer">
        <div className="assistant-avatar" title="OpenRouter Model">
          <Bot size={17} />
        </div>
        <div className="assistant-answer-content">
          <div className="answer-byline">
            <strong>OpenRouter</strong>
            <span>{message.model || 'Open Source Model'}</span>
            <button
              type="button"
              className="copy-report-button"
              onClick={() => void handleCopy()}
              title="Copy response"
            >
              {copied ? (
                <>
                  <Check size={14} /> Copied
                </>
              ) : (
                <>
                  <Copy size={14} /> Copy
                </>
              )}
            </button>
          </div>

          {/* Structured Sources Section */}
          {message.sources && message.sources.length > 0 && (
            <div className="sources-container">
              <div className="sources-header">
                <Globe size={13} className="sources-header-icon" />
                <span>Research sources</span>
                <span className="sources-count">{message.sources.length}</span>
              </div>
              {message.confidence_score !== undefined && (
                <div className="research-confidence">
                  <strong>
                    Evidence confidence: {message.confidence_score}/100
                  </strong>
                  <span>{message.confidence_note}</span>
                </div>
              )}
              <div className="sources-grid">
                {message.sources.map((src, idx) => {
                  let domain = '';
                  try {
                    domain = new URL(src.url).hostname.replace(/^www\./, '');
                  } catch {
                    domain = 'web';
                  }
                  return (
                    <a
                      key={idx}
                      href={src.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="source-card"
                      title={[
                        src.snippet || src.title,
                        `Matched searches: ${src.matched_queries.join('; ')}`,
                      ].join('\n')}
                    >
                      <div className="source-card-main">
                        <span className="source-domain">{domain}</span>
                        <span className="source-title">{src.title || src.url}</span>
                        <span className="source-quality">
                          Quality estimate: {src.quality_score}/100
                          {' · '}
                          {src.matched_queries.length} searches
                        </span>
                      </div>
                      <ExternalLink size={12} className="source-external-icon" />
                    </a>
                  );
                })}
              </div>
            </div>
          )}

          {message.document_sources && message.document_sources.length > 0 && (
            <div className="document-sources-container">
              <div className="sources-header">
                <FileText size={13} className="sources-header-icon" />
                <span>Uploaded document excerpts</span>
                <span className="sources-count">
                  {message.document_sources.length}
                </span>
              </div>
              <div className="document-source-list">
                {message.document_sources.map((source) => (
                  <article
                    className="document-source-card"
                    key={source.source_id}
                  >
                    <div className="document-source-heading">
                      <strong>{source.source_id}</strong>
                      <span>
                        {source.filename}
                        {source.page_number !== null &&
                          ` · page ${source.page_number}`}
                      </span>
                      <span className="document-relevance">
                        Match {Math.round(source.retrieval_score * 100)}%
                      </span>
                    </div>
                    <p>{source.text}</p>
                  </article>
                ))}
              </div>
            </div>
          )}

          <article className="report-card">
            <section className="report-section report-summary">
              <MarkdownContent content={message.content} />
            </section>
          </article>
        </div>
      </div>
    </section>
  );
}
