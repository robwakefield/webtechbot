# Register frontend design

## Intent

Register is a focused public agent interface, not a marketing page. It should feel like opening a dependable instrument at a desk in normal indoor light: calm paper, hard rules, compact system labels, and one clear place to type. The first field receives focus on load so the user can ask a question immediately.

The visual language borrows from technical registers, equipment labels, and printed work sheets without turning the protocol into the product. The orange signal is used for action and active state, while green appears only for connection health.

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
| `--ok` | `#247457` | Ready connection state |
| `--error` | `#a42d13` | Connection and request errors |

The background uses a very faint 24px square ruling rather than a gradient. Surfaces are opaque. Depth is limited to the composer’s offset hard shadow.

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

## Components and patterns

### Header

The wordmark, live AG-UI status, and new-conversation action are always visible. The abbreviated thread sits below the chat title; the exact endpoint and full thread remain available as the status title. After the agent returns a screenshot, a compact passive preview occupies the right side of the title area.

### Empty state

The empty state asks one direct question and explains retained context in one sentence. It does not use suggestions or onboarding that would compete with the composer.

### Messages

Messages are differentiated through labels and structure rather than speech bubbles. User text has a firm black left rule. Agent text uses the orange register label and supports safe CommonMark, links, quotations, lists, code blocks, and passive inline screenshots. Screenshot embeds are limited to same-origin `/screenshots/<safe filename>.png` paths and retain useful alt text. Raw HTML is skipped and remote images are not loaded.

### Composer

The composer is the strongest surface in the view. A bright rectangular Send control anchors its lower right. Enter sends; Shift+Enter adds a line. Running state disables the field, send, and new-conversation actions to protect conversation state.

### Status and errors

Gray means the endpoint is configured but not yet tested, green means ready, orange means working, and dark red means the last connection failed. Errors appear directly above the composer with a clear label and the received error detail. Status text uses `role="status"`; request errors use `role="alert"`.

## Motion

One short upward reveal introduces the empty state and each message. The only repeating motion is the active status/pending response indicator. `prefers-reduced-motion: reduce` reduces all animation and transition durations to effectively zero.

## Accessibility

- Semantic landmarks: header, main, section, ordered message list, form, and footer.
- The textarea has an accessible label and is focused on first load and after a new conversation.
- All actions are native buttons; the brand skip link targets the main region.
- Orange 3px focus rings are visible on keyboard focus.
- The transcript is a polite live region and marks itself busy during a run.
- Screenshot previews are passive images with descriptive alternatives.
- Text and essential status colors meet readable contrast against their surfaces.
- Raw HTML from agent markdown is never rendered; external links open with `rel="noreferrer"`.

## Conversation behavior

- `VITE_AGUI_URL` configures the endpoint; the fallback is `http://localhost:7777/agui`.
- A UUID thread ID is stored under `register.threadId` in local storage so server-side SQLite context survives reloads.
- One `HttpAgent` instance is retained for each conversation. New conversation creates both a new thread ID and a new agent, then clears the local transcript.
- User messages are passed through `addMessage` before awaiting `runAgent`.
- `TEXT_MESSAGE_CONTENT` deltas are accumulated by message ID. Final messages already seen through streaming are filtered out, avoiding duplicate partial/final output. A non-streamed final assistant message remains as a fallback.
- The newest complete safe screenshot reference is derived from assistant messages as they stream and is cleared with the local transcript on a new conversation.
