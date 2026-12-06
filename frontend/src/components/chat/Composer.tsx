import {
  type ChangeEvent,
  type FormEvent,
  type KeyboardEvent,
  type RefObject,
  useRef,
} from 'react';
import { ArrowUpRight, Cpu, FileText, Square, Upload, X } from 'lucide-react';
import type { RAGDocument } from '../../types/chat';

interface ComposerProps {
  draft: string;
  setDraft: (value: string) => void;
  onSubmit: () => void;
  loading: boolean;
  onStop: () => void;
  inputRef: RefObject<HTMLTextAreaElement>;
  documents: RAGDocument[];
  documentsLoaded: boolean;
  documentsUploading: boolean;
  documentsError: string | null;
  onUploadDocuments: (files: File[]) => void;
  onRemoveDocument: (documentId: string) => void;
  onClearDocumentsError: () => void;
}

export function Composer({
  draft,
  setDraft,
  onSubmit,
  loading,
  onStop,
  inputRef,
  documents,
  documentsLoaded,
  documentsUploading,
  documentsError,
  onUploadDocuments,
  onRemoveDocument,
  onClearDocumentsError,
}: ComposerProps) {
  const fileInputRef = useRef<HTMLInputElement>(null);

  const handleSubmit = (e?: FormEvent) => {
    if (e) e.preventDefault();
    if (!draft.trim() || loading || !documentsLoaded) return;
    onSubmit();
  };

  const handleFileSelection = (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    event.target.value = '';
    if (files.length > 0) onUploadDocuments(files);
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  return (
    <footer className="composer-area">
      {documents.length > 0 && (
        <div className="indexed-documents">
          <div className="indexed-documents-heading">
            <FileText size={14} />
            <span>
              {documents.length} document{documents.length === 1 ? '' : 's'} indexed
              {' · '}questions will use these documents
            </span>
          </div>
          <div className="indexed-document-list">
            {documents.map((document) => (
              <span className="indexed-document-chip" key={document.id}>
                <span className="indexed-document-name" title={document.filename}>
                  {document.filename}
                </span>
                <button
                  type="button"
                  className="remove-document-button"
                  onClick={() => onRemoveDocument(document.id)}
                  disabled={loading || documentsUploading}
                  aria-label={`Remove ${document.filename} from the document index`}
                  title={`Remove ${document.filename}`}
                >
                  <X size={13} />
                </button>
              </span>
            ))}
          </div>
        </div>
      )}
      <form className="composer" onSubmit={handleSubmit}>
        <input
          ref={fileInputRef}
          className="document-file-input"
          type="file"
          accept=".pdf,.docx,.md,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/markdown,text/plain"
          multiple
          onChange={handleFileSelection}
          aria-label="Choose documents to upload"
          tabIndex={-1}
        />
        <textarea
          ref={inputRef}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Ask any research inquiry (e.g. 'Evaluate the scalability of molten salt thorium reactors')..."
          aria-label="Chat research input"
          rows={2}
          disabled={loading || !documentsLoaded}
        />

        <div className="composer-controls">
          <div className="composer-hint">
            <span className="composer-lock">
              <Cpu size={13} />
            </span>
            <span>
              {!documentsLoaded
                ? 'Loading indexed documents…'
                : documents.length > 0
                  ? 'Answers grounded in indexed documents'
                  : 'Target: Configured in OPENROUTER_MODEL'}
            </span>
          </div>

          <div className="composer-actions">
            <button
              type="button"
              className="upload-documents-button"
              onClick={() => fileInputRef.current?.click()}
              disabled={loading || documentsUploading || !documentsLoaded}
              title="Upload PDF, DOCX, Markdown, or text documents"
            >
              <Upload size={14} />
              <span>{documentsUploading ? 'Indexing…' : 'Upload files'}</span>
            </button>
            <span className="keyboard-hint">
              <kbd>Return ↵</kbd> to submit · <kbd>Shift + ↵</kbd> new line
            </span>

            <button
              className={`send-button ${loading ? 'send-button-stop' : ''}`}
              type={loading ? 'button' : 'submit'}
              onClick={loading ? onStop : undefined}
              disabled={!loading && (!draft.trim() || !documentsLoaded)}
              aria-label={loading ? 'Stop generating' : 'Send research prompt'}
              title={loading ? 'Stop generating' : 'Send research prompt'}
            >
              {loading ? (
                <Square size={13} fill="currentColor" />
              ) : (
                <ArrowUpRight size={18} strokeWidth={2.4} />
              )}
            </button>
          </div>
        </div>
      </form>

      {documentsError && (
        <div className="rag-upload-error" role="alert">
          <span>{documentsError}</span>
          <button
            type="button"
            onClick={onClearDocumentsError}
            aria-label="Dismiss document error"
          >
            <X size={14} />
          </button>
        </div>
      )}

      <p className="disclaimer">
        {documents.length > 0
          ? 'Document questions use your indexed files and the configured OpenRouter model.'
          : 'Research reports are synthesized using OpenRouter models and Tavily search verification. Guardrails enforce research scope.'}
      </p>
    </footer>
  );
}
