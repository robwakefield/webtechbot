import { type FormEvent, useEffect, useRef, useState } from "react";

const WORKFLOW_ENDPOINT = "/workflows/url-technology-analysis/runs";
const SESSION_KEY = "register.analysisSessionId";

type RunState = "idle" | "running" | "complete" | "error" | "cancelled";
type StageState = "waiting" | "active" | "complete" | "error";

type WorkflowEvent = {
  event?: unknown;
  step_name?: unknown;
  step_index?: unknown;
  content?: unknown;
  error?: unknown;
};

type Finding = {
  technology: string;
  reasoning: string;
  confidence: string;
  confidencePercent: number | null;
  evidence: string[];
};

type AnalysisResult = {
  summary: string;
  findings: Finding[];
};

type AnalysisStage = {
  key: "opening" | "matching" | "reporting";
  index: string;
  label: string;
  description: string;
  state: StageState;
  eventName?: string;
};

const INITIAL_STAGES: AnalysisStage[] = [
  {
    key: "opening",
    index: "01",
    label: "Open the page",
    description: "Connect to the address and read the public page.",
    state: "waiting",
  },
  {
    key: "matching",
    index: "02",
    label: "Extract and match",
    description: "Compare page signals with known technology rules.",
    state: "waiting",
  },
  {
    key: "reporting",
    index: "03",
    label: "Prepare the report",
    description: "Organize the matches and supporting evidence.",
    state: "waiting",
  },
];

/** Returns a stable workflow session identifier, creating one on first use. */
function loadSessionId(): string {
  const stored = localStorage.getItem(SESSION_KEY);
  if (stored) return stored;

  const id = crypto.randomUUID();
  localStorage.setItem(SESSION_KEY, id);
  return id;
}

/** Converts an unknown scalar or object into readable plain text. */
function plainText(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (value && typeof value === "object") {
    try {
      return JSON.stringify(value);
    } catch {
      return "";
    }
  }
  return "";
}

/** Normalizes confidence into a label and an optional percentage. */
function normalizeConfidence(value: unknown): Pick<Finding, "confidence" | "confidencePercent"> {
  if (typeof value === "number" && Number.isFinite(value)) {
    const percent = Math.round(value >= 0 && value <= 1 ? value * 100 : value);
    const bounded = Math.min(100, Math.max(0, percent));
    return { confidence: `${bounded}%`, confidencePercent: bounded };
  }

  const label = plainText(value) || "Not stated";
  const numeric = label.match(/^(?:confidence\s*[:—-]?\s*)?(\d{1,3})(?:\s*%)?$/i);
  const percent = numeric ? Math.min(100, Number(numeric[1])) : null;
  return { confidence: percent === null ? label : `${percent}%`, confidencePercent: percent };
}

/** Validates and normalizes the workflow's structured final output. */
function parseResult(value: unknown): AnalysisResult | null {
  let candidate = value;

  for (let depth = 0; depth < 3 && typeof candidate === "string"; depth += 1) {
    const source = candidate.trim().replace(/^```(?:json)?\s*|\s*```$/gi, "");
    try {
      candidate = JSON.parse(source);
    } catch {
      return null;
    }
  }

  if (!candidate || typeof candidate !== "object") return null;
  const record = candidate as Record<string, unknown>;
  if (!("summary" in record) && "content" in record) return parseResult(record.content);
  if (typeof record.summary !== "string" || !Array.isArray(record.findings)) return null;

  const findings = record.findings.flatMap((item): Finding[] => {
    if (!item || typeof item !== "object") return [];
    const finding = item as Record<string, unknown>;
    const technology = plainText(finding.technology);
    if (!technology) return [];
    const rawEvidence = Array.isArray(finding.evidence)
      ? finding.evidence
      : finding.evidence == null
        ? []
        : [finding.evidence];

    return [{
      technology,
      reasoning: plainText(finding.reasoning) || "No reasoning was returned.",
      ...normalizeConfidence(finding.confidence),
      evidence: rawEvidence.map(plainText).filter(Boolean),
    }];
  });

  return { summary: record.summary.trim(), findings };
}

/** Maps each streamed backend step to its represented visible analysis stages. */
function stageKeys(event: WorkflowEvent): AnalysisStage["key"][] {
  const name = plainText(event.step_name).toLowerCase();
  if (/report|summar|present|format/.test(name)) return ["reporting"];
  if (/collect/.test(name)) return ["opening", "matching"];
  if (/extract|match|detect|technolog|inspect|analy/.test(name)) return ["matching"];
  if (/open|fetch|load|visit|observ/.test(name)) return ["opening"];

  const rawIndex = Array.isArray(event.step_index) ? event.step_index[0] : event.step_index;
  if (rawIndex === 0) return ["opening", "matching"];
  if (rawIndex === 1) return ["reporting"];
  return [];
}

/** Reads SSE frames without assuming network chunks align to lines or events. */
async function readEventStream(
  response: Response,
  onEvent: (name: string, payload: WorkflowEvent) => void,
): Promise<void> {
  if (!response.ok) {
    const body = (await response.text()).trim();
    let detail = body;
    try {
      const parsed = JSON.parse(body) as { detail?: unknown };
      detail = plainText(parsed.detail) || body;
    } catch {
      // Keep plain-text server responses unchanged.
    }
    throw new Error(detail || `The server returned ${response.status}.`);
  }
  if (!response.body) throw new Error("The analysis stream was not available.");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const processFrame = (frame: string) => {
    let eventName = "";
    const data: string[] = [];

    for (const rawLine of frame.replace(/^\uFEFF/, "").split(/\r\n|\r|\n/)) {
      if (!rawLine || rawLine.startsWith(":")) continue;
      const colon = rawLine.indexOf(":");
      const field = colon === -1 ? rawLine : rawLine.slice(0, colon);
      let fieldValue = colon === -1 ? "" : rawLine.slice(colon + 1);
      if (fieldValue.startsWith(" ")) fieldValue = fieldValue.slice(1);
      if (field === "event") eventName = fieldValue;
      if (field === "data") data.push(fieldValue);
    }

    if (!data.length || data.join("\n") === "[DONE]") return;
    let payload: WorkflowEvent;
    try {
      payload = JSON.parse(data.join("\n")) as WorkflowEvent;
    } catch {
      throw new Error("The analysis stream returned unreadable data.");
    }
    const resolvedName = eventName || plainText(payload.event);
    if (resolvedName) onEvent(resolvedName, payload);
  };

  const processCompleteFrames = () => {
    let separator = buffer.match(/\r\n\r\n|\n\n|\r\r/);
    while (separator?.index !== undefined) {
      processFrame(buffer.slice(0, separator.index));
      buffer = buffer.slice(separator.index + separator[0].length);
      separator = buffer.match(/\r\n\r\n|\n\n|\r\r/);
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    processCompleteFrames();
  }
  buffer += decoder.decode();
  processCompleteFrames();
  if (buffer.trim()) processFrame(buffer);
}

/** Presents the streamed URL technology workflow as a separate Register instrument. */
export default function AnalyzePage() {
  const [sessionId] = useState(loadSessionId);
  const [url, setUrl] = useState("");
  const [submittedUrl, setSubmittedUrl] = useState("");
  const [runState, setRunState] = useState<RunState>("idle");
  const [status, setStatus] = useState("Ready for a web address");
  const [stages, setStages] = useState(INITIAL_STAGES);
  const [result, setResult] = useState<AnalysisResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const errorRef = useRef<HTMLDivElement>(null);
  const resultsRef = useRef<HTMLHeadingElement>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const runNumberRef = useRef(0);

  useEffect(() => {
    inputRef.current?.focus();
    return () => controllerRef.current?.abort();
  }, []);

  useEffect(() => {
    if (runState === "error") errorRef.current?.focus();
    if (runState === "complete") resultsRef.current?.focus();
  }, [runState]);

  const running = runState === "running";

  /** Applies a state change to the visible stage represented by an SSE step. */
  function updateStage(event: WorkflowEvent, state: StageState) {
    const keys = stageKeys(event);
    if (!keys.length) return;
    const eventName = plainText(event.step_name);
    setStages((current) => current.map((stage) =>
      keys.includes(stage.key) ? { ...stage, state, eventName: eventName || stage.eventName } : stage,
    ));
  }

  /** Stops the active request and returns focus to the URL field. */
  function cancelRun() {
    if (!running) return;
    runNumberRef.current += 1;
    controllerRef.current?.abort();
    setRunState("cancelled");
    setStatus("Analysis stopped");
    window.setTimeout(() => inputRef.current?.focus(), 0);
  }

  /** Starts the locked URL analysis workflow and handles its streamed events. */
  async function submitAnalysis(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (running) return;

    const candidate = url.trim();
    let parsedUrl: URL;
    try {
      parsedUrl = new URL(candidate);
      if (!/^https?:$/.test(parsedUrl.protocol)) throw new Error();
    } catch {
      setError("Enter a full web address beginning with http:// or https://.");
      setRunState("error");
      inputRef.current?.focus();
      return;
    }

    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const runNumber = runNumberRef.current + 1;
    runNumberRef.current = runNumber;
    let completed = false;
    let latestResult: AnalysisResult | null = null;

    setSubmittedUrl(candidate);
    setRunState("running");
    setStatus("Starting the workflow");
    setStages(INITIAL_STAGES);
    setResult(null);
    setError(null);

    try {
      const body = new URLSearchParams({
        message: JSON.stringify({ url: candidate }),
        stream: "true",
        session_id: sessionId,
      });
      const response = await fetch(WORKFLOW_ENDPOINT, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body,
        signal: controller.signal,
      });

      await readEventStream(response, (name, payload) => {
        if (runNumberRef.current !== runNumber) return;
        const stepName = plainText(payload.step_name);

        if (name === "WorkflowStarted") {
          setStatus("Workflow started");
        } else if (name === "StepStarted") {
          updateStage(payload, "active");
          setStatus(stepName ? `Running ${stepName}` : "Running the next stage");
        } else if (name === "StepCompleted") {
          updateStage(payload, "complete");
          latestResult = parseResult(payload.content) ?? latestResult;
          setStatus(stepName ? `Completed ${stepName}` : "Stage completed");
        } else if (name === "StepError" || name === "WorkflowError") {
          if (name === "StepError") updateStage(payload, "error");
          if (name === "WorkflowError") {
            setStages((current) => current.map((stage) =>
              stage.state === "active" ? { ...stage, state: "error" } : stage,
            ));
          }
          throw new Error(plainText(payload.error) || "The workflow could not complete the analysis.");
        } else if (name === "WorkflowCompleted") {
          const finalResult = parseResult(payload.content) ?? latestResult;
          if (!finalResult) throw new Error("The workflow completed without a readable report.");
          latestResult = finalResult;
          completed = true;
          setStages((current) => current.map((stage) => ({ ...stage, state: "complete" })));
          setResult(finalResult);
          setRunState("complete");
          setStatus("Analysis complete");
        }
      });

      if (runNumberRef.current === runNumber && !completed) {
        throw new Error("The analysis stream ended before a final report arrived.");
      }
    } catch (runError) {
      if (controller.signal.aborted || runNumberRef.current !== runNumber) return;
      controller.abort();
      const message = runError instanceof Error && runError.message
        ? runError.message
        : "The analysis could not be completed.";
      setError(message);
      setRunState("error");
      setStatus("Analysis failed");
      setStages((current) => current.map((stage) =>
        stage.state === "active" ? { ...stage, state: "error" } : stage,
      ));
    }
  }

  return (
    <div className="app-shell app-shell--analyze">
      <header className="topbar">
        <a className="brand" href="#main" aria-label="Register URL analysis">
          <span className="brand-mark" aria-hidden="true"><i /><i /></span>
          <span>REGISTER</span>
        </a>
        <nav className="page-nav" aria-label="Primary navigation">
          <a href="/">Chat</a>
          <a href="/analyze" aria-current="page">Analyze</a>
        </nav>
        <div className={`connection connection--${runState}`} role="status" aria-live="polite">
          <span className="connection-dot" aria-hidden="true" />
          <span>{status}</span>
        </div>
      </header>

      <main id="main" className="analysis-workspace">
        <div className="rail" aria-hidden="true">
          <span>R/02</span><div /><span>URL ANALYSIS</span>
        </div>

        <section className="analysis" aria-labelledby="analysis-title">
          <header className="analysis-heading">
            <div>
              <p className="eyebrow">Technology register · streamed workflow</p>
              <h1 id="analysis-title">Read the site’s signals</h1>
            </div>
            <p className="analysis-intro">
              Enter one public page. Register will inspect its visible signals, compare them with
              known technology rules, and return the evidence behind each finding.
            </p>
          </header>

          <form className="analysis-form" onSubmit={submitAnalysis} noValidate>
            <div className="url-field">
              <label htmlFor="analysis-url">Web address</label>
              <input
                id="analysis-url"
                ref={inputRef}
                type="url"
                inputMode="url"
                autoComplete="url"
                placeholder="https://example.com"
                value={url}
                onChange={(inputEvent) => setUrl(inputEvent.target.value)}
                aria-describedby="url-guidance"
                disabled={running}
                required
              />
              <p id="url-guidance">Use a full address beginning with http:// or https://.</p>
            </div>
            <div className="analysis-form__actions">
              <button className="analysis-submit" type="submit" disabled={running || !url.trim()}>
                <span>{running ? "Analyzing" : "Analyze URL"}</span>
                <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M3 10h13M11 5l5 5-5 5" /></svg>
              </button>
              {running ? (
                <button className="cancel-button" type="button" onClick={cancelRun}>Stop analysis</button>
              ) : null}
            </div>
          </form>

          {error ? (
            <div className="analysis-error" ref={errorRef} role="alert" tabIndex={-1}>
              <span>Analysis failed</span>
              <p>{error}</p>
            </div>
          ) : null}

          <section className="workflow-panel" aria-labelledby="workflow-title" aria-busy={running}>
            <div className="workflow-panel__heading">
              <div>
                <p className="section-index">PROCESS / 01—03</p>
                <h2 id="workflow-title">Workflow progress</h2>
              </div>
              <p className={`run-badge run-badge--${runState}`}>{status}</p>
            </div>
            <ol className="stage-list">
              {stages.map((stage) => (
                <li className={`stage stage--${stage.state}`} key={stage.key}>
                  <span className="stage__index">{stage.index}</span>
                  <div className="stage__copy">
                    <h3>{stage.label}</h3>
                    <p>{stage.description}</p>
                    {stage.eventName ? <code>EVENT / {stage.eventName}</code> : null}
                  </div>
                  <span className="stage__state">
                    {stage.state === "active" ? "In progress" : stage.state}
                  </span>
                </li>
              ))}
            </ol>
          </section>

          {result ? (
            <section className="analysis-report" aria-labelledby="report-title">
              <div className="report-heading">
                <p className="section-index">REPORT / {String(result.findings.length).padStart(2, "0")} FINDINGS</p>
                <h2 id="report-title" ref={resultsRef} tabIndex={-1}>Technology report</h2>
                <p className="report-url">{submittedUrl}</p>
              </div>
              <div className="summary-card">
                <span>Summary</span>
                <p>{result.summary || "No summary was returned."}</p>
              </div>
              {result.findings.length ? (
                <ol className="finding-list">
                  {result.findings.map((finding, index) => (
                    <li className="finding" key={`${finding.technology}-${index}`}>
                      <div className="finding__title">
                        <span>{String(index + 1).padStart(2, "0")}</span>
                        <h3>{finding.technology}</h3>
                      </div>
                      <div className="finding__body">
                        <p className="finding__reasoning">{finding.reasoning}</p>
                        <div className="confidence">
                          <span>Confidence</span>
                          <strong>{finding.confidence}</strong>
                          {finding.confidencePercent !== null ? (
                            <span className="confidence__track" aria-hidden="true">
                              <i style={{ width: `${finding.confidencePercent}%` }} />
                            </span>
                          ) : null}
                        </div>
                        <div className="evidence">
                          <h4>Evidence</h4>
                          {finding.evidence.length ? (
                            <ul>{finding.evidence.map((item, evidenceIndex) => <li key={evidenceIndex}>{item}</li>)}</ul>
                          ) : <p>No evidence detail was returned.</p>}
                        </div>
                      </div>
                    </li>
                  ))}
                </ol>
              ) : (
                <p className="no-findings">No technology findings were returned for this page.</p>
              )}
            </section>
          ) : null}
        </section>
      </main>

      <footer className="footer">
        <span>REGISTER / URL TECHNOLOGY ANALYSIS</span>
        <span>WORKFLOW · SSE STREAM</span>
      </footer>
    </div>
  );
}
