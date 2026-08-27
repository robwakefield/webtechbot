# Register frontend design

## Intent

Register is a focused public agent interface, not a marketing page. It should feel like opening a dependable instrument at a desk in normal indoor light: calm paper, hard rules, compact system labels, and one clear place to type. Chat remains at `/`; the separate `/analyze` instrument accepts one URL for streamed technology analysis. The first field receives focus on either page so the user can act immediately.

The visual language borrows from technical registers, equipment labels, and printed work sheets without turning the protocol into the product. The orange signal is used for action and active state, while green is reserved for confirmed readiness and completion.

## Tokens

Tokens are CSS custom properties in `web/src/styles.css`.

| Token | Value | Use |
| --- | --- | --- |
| `--paper` | `#f0eee8` | Warm page background |
| `--surface` | `#faf9f5` | Composer surface |
| `--ink` | `#171915` | Main text and strong rules |
| `--muted` | `#666a62` | Secondary copy and metadata |
| `--line` | `#c9c7bf` | Quiet dividers |
| `--line-strong` | `#9d9f97` | Section boundaries |
| `--signal` | `#e44c24` | Primary action and activity |
| `--signal-dark` | `#a42d13` | Accessible signal text and hover |
| `--ok` | `#247457` | Ready and completed state |
| `--error` | `#a42d13` | Connection and request errors |

The background uses a very faint 24px square ruling rather than a gradient. Surfaces are opaque. Depth is limited to offset hard shadows on the primary input and report summary surfaces.

## Typography

- **Manrope** is the interface and response face. Its clean geometry reads well for sustained chat but is less generic than a platform default.
- **IBM Plex Mono** is reserved for the brand, status, labels, keyboard hints, and code. It gives technical structure without making all copy feel like a terminal.
- Product headings use tight tracking and moderate scale. There is no oversized hero copy.
- The hosted font import falls back to `sans-serif` and `monospace`; the interface remains usable if the network font request is unavailable.

## Layout and spacing

- Desktop uses a narrow indexed rail and a centered chat workspace, capped at 1180px.
- The transcript line length is capped at 780px, while the composer spans the usable chat width.
- Spacing is intentionally roomy around the empty state and denser once conversation begins.
- The composer stays after the flexible transcript region, making it immediately available without visually floating over content.
- Below 720px, the rail is removed, message labels stack above content, header actions become compact, and controls retain at least 38px targets.
- The analysis page uses a wider report canvas within the same indexed-rail frame. Its three stages form a horizontal register on desktop and a compact vertical sequence below 720px.

## Components and patterns

### Header

The wordmark and clear Chat/Analyze navigation are always visible. Chat retains its live AG-UI status and new-conversation action. The abbreviated thread sits below the chat title; the exact endpoint and full thread remain available as the status title. After the agent returns a screenshot, a compact passive preview occupies the right side of the title area. Analyze replaces the chat actions with concise workflow status.

### URL analysis

The URL field and orange Analyze URL action form one clear entry point. A secondary Stop analysis action appears only while running. The progress register shows opening, extracting and matching, and reporting as waiting, active, complete, or failed; received backend step names remain visible as event labels rather than being replaced by invented system language.

The final report separates a plain-language summary from numbered technology findings. Each finding gives reasoning, a written confidence value with a supplemental bar when numeric, and evidence as readable text rows. Output is rendered only as React text, never as HTML. Long URLs, technology names, and evidence wrap rather than widening the page.

### Empty state

The empty state asks one direct question and explains retained context in one sentence. It does not use suggestions or onboarding that would compete with the composer.

### Messages

Messages are differentiated through labels and structure rather than speech bubbles. User text has a firm black left rule. Agent text uses the orange register label and supports safe CommonMark, links, quotations, lists, code blocks, and passive inline screenshots. Screenshot embeds are limited to same-origin `/screenshots/<safe filename>.png` paths and retain useful alt text. Raw HTML is skipped and remote images are not loaded.

### Composer

The composer is the strongest surface in the view. A bright rectangular Send control anchors its lower right. Enter sends; Shift+Enter adds a line. Running state disables the field, send, and new-conversation actions to protect conversation state.

### Status and errors

In chat, gray means the endpoint is configured but not yet tested, green means ready, orange means working, and dark red means the last connection failed. Analysis uses the same sequence for waiting, active, completed, and failed workflow states. Errors stay next to the relevant input with a clear label and received detail. Status text uses `role="status"`; request errors use `role="alert"`.

## Motion

One short upward reveal introduces the empty state, each message, and a completed analysis report. Repeating motion is limited to active status, pending response, and the current analysis-stage rule. `prefers-reduced-motion: reduce` reduces all animation and transition durations to effectively zero.

## Accessibility

- Semantic landmarks: header, main, section, ordered message list, form, and footer.
- The textarea has an accessible label and is focused on first load and after a new conversation.
- The URL input is focused on analysis-page load and after cancellation. Completion moves focus to the report heading; workflow errors move focus to the alert.
- All actions are native buttons; the brand skip link targets the main region.
- Orange 3px focus rings are visible on keyboard focus.
- The transcript is a polite live region and marks itself busy during a run.
- Screenshot previews are passive images with descriptive alternatives.
- Text and essential status colors meet readable contrast against their surfaces.
- Raw HTML from agent markdown is never rendered; external links open with `rel="noreferrer"`.
- Stream status is announced politely, errors use `role="alert"`, the progress region exposes its busy state, and confidence is always written as text rather than conveyed by a bar alone.

## Analysis behavior

- `/analyze` is selected with a small pathname switch; `/` continues to render the existing chat without a router dependency.
- A UUID stored under `register.analysisSessionId` supplies a stable workflow session. Every run posts the locked URL message contract as form data with streaming enabled.
- The SSE reader retains partial chunks, supports CRLF and LF frame boundaries, joins multi-line data fields, and processes workflow/step start, completion, and error events.
- Starting another request or leaving the page aborts the prior fetch. The visible Stop analysis action also aborts the current request and returns focus to the URL field.

## Conversation behavior

- `VITE_AGUI_URL` configures the endpoint; the fallback is `http://localhost:7777/agui`.
- A UUID thread ID is stored under `register.threadId` in local storage so server-side SQLite context survives reloads.
- One `HttpAgent` instance is retained for each conversation. New conversation creates both a new thread ID and a new agent, then clears the local transcript.
- User messages are passed through `addMessage` before awaiting `runAgent`.
- `TEXT_MESSAGE_CONTENT` deltas are accumulated by message ID. Final messages already seen through streaming are filtered out, avoiding duplicate partial/final output. A non-streamed final assistant message remains as a fallback.
- The newest complete safe screenshot reference is derived from assistant messages as they stream and is cleared with the local transcript on a new conversation.
