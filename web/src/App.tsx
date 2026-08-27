import { HttpAgent, type AgentSubscriber, type Message } from "@ag-ui/client";
import {
  type FormEvent,
  type KeyboardEvent,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Markdown from "react-markdown";
import AnalyzePage from "./AnalyzePage";

const ENDPOINT = import.meta.env.VITE_AGUI_URL?.trim() || "/agui";
const THREAD_KEY = "register.threadId";
const SAFE_SCREENSHOT_URL =
  /^\/screenshots\/[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.png$/i;

type DisplayMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
};

type ConnectionState = "idle" | "ready" | "running" | "error";

type Screenshot = {
  src: string;
  alt: string;
};

/** Returns a stable conversation identifier, creating one on first use. */
function loadThreadId(): string {
  const stored = localStorage.getItem(THREAD_KEY);
  if (stored) return stored;

  const id = crypto.randomUUID();
  localStorage.setItem(THREAD_KEY, id);
  return id;
}

/** Converts unknown thrown values into clear user-facing text. */
function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return "The agent did not return a response.";
}

/** Finds the last complete, safe screenshot reference in assistant Markdown. */
function findNewestScreenshot(messages: DisplayMessage[]): Screenshot | null {
  let newest: Screenshot | null = null;
  const imagePattern =
    /!\[([^\]\n]*)\]\(\s*(\/screenshots\/[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.png)(?:\s+(?:"[^"\n]*"|'[^'\n]*'|\([^\)\n]*\)))?\s*\)/gi;

  for (const message of messages) {
    if (message.role !== "assistant") continue;
    for (const match of message.content.matchAll(imagePattern)) {
      if (SAFE_SCREENSHOT_URL.test(match[2])) {
        newest = {
          src: match[2],
          alt: match[1].trim() || "Agent screenshot",
        };
      }
    }
  }

  return newest;
}

/** Renders safe CommonMark without enabling raw HTML. */
function MessageContent({ content }: { content: string }) {
  return (
    <Markdown
      skipHtml
      components={{
        a: ({ children, ...props }) => (
          <a {...props} target="_blank" rel="noreferrer">
            {children}
          </a>
        ),
        img: ({ src, alt }) => {
          const safeSrc = typeof src === "string" && SAFE_SCREENSHOT_URL.test(src)
            ? src
            : null;
          const label = alt?.trim() || "Agent screenshot";

          if (!safeSrc) {
            return <span className="blocked-image">Image unavailable · {label}</span>;
          }

          return (
            <span className="message-screenshot">
              <img src={safeSrc} alt={label} loading="lazy" />
            </span>
          );
        },
      }}
    >
      {content}
    </Markdown>
  );
}

/** Runs one persistent AG-UI conversation and presents its streamed transcript. */
function ChatPage() {
  const [threadId, setThreadId] = useState(loadThreadId);
  const [messages, setMessages] = useState<DisplayMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [connection, setConnection] = useState<ConnectionState>("idle");
  const [receiving, setReceiving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [initialAgent] = useState(() => new HttpAgent({ url: ENDPOINT, threadId }));
  const agentRef = useRef(initialAgent);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const transcriptRef = useRef<HTMLDivElement>(null);
  const newestScreenshot = useMemo(() => findNewestScreenshot(messages), [messages]);

  useEffect(() => {
    textareaRef.current?.focus();
  }, [threadId]);

  useLayoutEffect(() => {
    const transcript = transcriptRef.current;
    if (transcript) transcript.scrollTop = transcript.scrollHeight;
  }, [messages, connection]);

  const running = connection === "running";

  /** Starts a new server context and clears only the local transcript. */
  function startNewConversation() {
    if (running) return;

    const nextThreadId = crypto.randomUUID();
    localStorage.setItem(THREAD_KEY, nextThreadId);
    agentRef.current = new HttpAgent({ url: ENDPOINT, threadId: nextThreadId });
    setThreadId(nextThreadId);
    setMessages([]);
    setDraft("");
    setError(null);
    setReceiving(false);
    setConnection("idle");
  }

  /** Adds a user message, then streams one assistant message by event id. */
  async function submitMessage(event?: FormEvent) {
    event?.preventDefault();
    const content = draft.trim();
    if (!content || running) return;

    const agent = agentRef.current;
    const userMessage: Message = {
      id: crypto.randomUUID(),
      role: "user",
      content,
    };
    const assistantIds = new Set<string>();
    const subscriber: AgentSubscriber = {
      onTextMessageContentEvent: ({ event: delta }) => {
        assistantIds.add(delta.messageId);
        setReceiving(true);
        setMessages((current) => {
          const existing = current.findIndex((message) => message.id === delta.messageId);
          if (existing === -1) {
            return [
              ...current,
              { id: delta.messageId, role: "assistant", content: delta.delta },
            ];
          }

          return current.map((message, index) =>
            index === existing
              ? { ...message, content: message.content + delta.delta }
              : message,
          );
        });
      },
    };

    setDraft("");
    setError(null);
    setReceiving(false);
    setConnection("running");
    setMessages((current) => [
      ...current,
      { id: userMessage.id, role: "user", content },
    ]);
    agent.addMessage(userMessage);

    try {
      const result = await agent.runAgent({}, subscriber);
      const unstreamed = result.newMessages.filter(
        (message): message is Message & { role: "assistant"; content: string } =>
          message.role === "assistant" &&
          typeof message.content === "string" &&
          Boolean(message.content) &&
          !assistantIds.has(message.id),
      );
      if (unstreamed.length) {
        setMessages((current) => [
          ...current,
          ...unstreamed.map(({ id, content: response }) => ({
            id,
            role: "assistant" as const,
            content: response,
          })),
        ]);
      }
      setReceiving(false);
      setConnection("ready");
    } catch (runError) {
      setError(errorMessage(runError));
      setReceiving(false);
      setConnection("error");
    }
  }

  /** Sends on Enter while preserving Shift+Enter for a newline. */
  function handleComposerKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void submitMessage();
    }
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="#main" aria-label="Register chat">
          <span className="brand-mark" aria-hidden="true">
            <i />
            <i />
          </span>
          <span>REGISTER</span>
        </a>

        <nav className="page-nav" aria-label="Primary navigation">
          <a href="/" aria-current="page">Chat</a>
          <a href="/analyze">Analyze</a>
        </nav>

        <div className="topbar-actions">
          <div
            className={`connection connection--${connection}`}
            title={`${ENDPOINT} · thread ${threadId}`}
            role="status"
          >
            <span className="connection-dot" aria-hidden="true" />
            <span>
              {running
                ? "Agent working"
                : connection === "error"
                  ? "Connection issue"
                  : connection === "ready"
                    ? "AG-UI ready"
                    : "AG-UI configured"}
            </span>
          </div>
          <button
            className="new-button"
            type="button"
            onClick={startNewConversation}
            disabled={running}
          >
            <span aria-hidden="true">＋</span>
            New conversation
          </button>
        </div>
      </header>

      <main id="main" className="workspace">
        <div className="rail" aria-hidden="true">
          <span>R/01</span>
          <div />
          <span>AGENT CHANNEL</span>
        </div>

        <section className="chat" aria-labelledby="chat-title">
          <div className="chat-heading">
            <div className="chat-heading__copy">
              <p className="eyebrow">Public agent · active thread</p>
              <h1 id="chat-title">Ask the agent</h1>
              <p className="thread-label" aria-label={`Current thread ${threadId}`}>
                THREAD / {threadId.slice(0, 8).toUpperCase()}
              </p>
            </div>
            {newestScreenshot ? (
              <figure className="heading-screenshot">
                <img
                  src={newestScreenshot.src}
                  alt={`Latest screenshot: ${newestScreenshot.alt}`}
                />
              </figure>
            ) : null}
          </div>

          <div className="transcript" ref={transcriptRef} aria-live="polite" aria-busy={running}>
            {messages.length === 0 ? (
              <div className="empty-state">
                <span className="empty-index">01</span>
                <div>
                  <h2>What do you need to know?</h2>
                  <p>Ask a question below. This conversation keeps its context when you return.</p>
                </div>
              </div>
            ) : (
              <ol className="message-list">
                {messages.map((message) => (
                  <li className={`message message--${message.role}`} key={message.id}>
                    <p className="message-role">
                      {message.role === "assistant" ? "REGISTER / AGENT" : "YOU"}
                    </p>
                    <div className="message-body">
                      {message.role === "assistant" ? (
                        <MessageContent content={message.content} />
                      ) : (
                        <p>{message.content}</p>
                      )}
                    </div>
                  </li>
                ))}
                {running && !receiving ? (
                  <li className="message message--assistant message--pending">
                    <p className="message-role">REGISTER / AGENT</p>
                    <div className="pending-line" aria-label="Waiting for response">
                      <span />
                      <span />
                      <span />
                    </div>
                  </li>
                ) : null}
              </ol>
            )}
          </div>

          {error ? (
            <div className="error-banner" role="alert">
              <span>Request failed</span>
              <p>{error}</p>
            </div>
          ) : null}

          <form className="composer" onSubmit={submitMessage}>
            <label htmlFor="message">Message</label>
            <textarea
              id="message"
              ref={textareaRef}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={handleComposerKeyDown}
              placeholder="Ask one question…"
              rows={2}
              disabled={running}
            />
            <div className="composer-footer">
              <p>
                <span><kbd>Enter</kbd> send</span>
                <span className="newline-hint">· <kbd>Shift Enter</kbd> new line</span>
              </p>
              <button type="submit" disabled={running || !draft.trim()}>
                <span>{running ? "Working" : "Send"}</span>
                <svg viewBox="0 0 20 20" aria-hidden="true">
                  <path d="M3 10h13M11 5l5 5-5 5" />
                </svg>
              </button>
            </div>
          </form>
        </section>
      </main>

      <footer className="footer">
        <span>REGISTER / DIRECT AGENT INTERFACE</span>
        <span>AG-UI · HTTP STREAM</span>
      </footer>
    </div>
  );
}

/** Selects the dedicated page without adding a client-side router dependency. */
export default function App() {
  const path = window.location.pathname.replace(/\/+$/, "") || "/";
  return path === "/analyze" ? <AnalyzePage /> : <ChatPage />;
}
