# Release notes

## 2027-01-01 — `/effort` works, and thinking is on by default

- `/effort` now changes thinking depth inside a session, from the next message and
  without a restart. The adapter turns the level Claude Code sends with each request
  into a budget: `low` 4,096, `medium` 6,144, `high` 8,192, `xhigh` and `max` 12,288.
- **Changed default:** `claude-qwen` alone now opens the thinking profile. Use
  `claude-qwen --thinking disabled` for the previous plain mode and its chats.
- `--thinking low|medium|high|xhigh|max` sets the starting level by passing
  `--effort` to Claude Code. This replaces the fixed budgets in the entry below.
- `CLAUDE_QWEN_THINKING_BUDGET` still fixes one budget for the session and
  overrides `/effort`.

## 2027-01-01 — Named thinking levels

- `claude-qwen --thinking low` uses a 4,096-token thinking budget and
  `claude-qwen --thinking high` uses 8,192. Plain `--thinking` is unchanged at
  4,096, and `CLAUDE_QWEN_THINKING_BUDGET` overrides either level.
- `minimal`, `medium`, `xhigh` and `max` now stop with an explanation. Previously
  a word such as `--thinking xhigh` was passed to Claude Code as a prompt.
- Documented that ModelScope's Messages route enforces thinking budgets but
  ignores effort levels.

## 2026-12-23 — Stream resilience and thinking-flag compatibility

Verified against Claude Code 2.1.356 (current latest) and ModelScope
`Qwen-Ambassador/Qwen4-Max`.

### Thinking-flag compatibility

- Claude Code 2.1.347 changed `--thinking` to require a mode word
  (`enabled|adaptive|disabled`) and 2.1.356 removed the flag entirely. The
  launcher now consumes `--thinking [enabled|adaptive|disabled]` and
  `--thinking=<mode>` itself: bare/`enabled`/`adaptive` select the thinking
  profile, `disabled` selects the plain profile, and the mode word never leaks
  to Claude Code as a positional prompt. `adaptive` maps to the fixed-budget
  thinking profile; the adapter remains authoritative for the wire parameter.

### Empty and thinking-only completion recovery

- The empty-completion retry now covers non-streaming responses too, and treats
  a thinking-only response (no text, no tool call) as empty.
- Requests with no executable tools — compaction and utility calls — hold the
  stream until usable content exists and retry once with thinking disabled.
  This targets the fatal "automatic compaction failed: summarization produced
  empty response" mode seen in thinking sessions.

### Dropped-stream recovery (opt-in)

- `CLAUDE_QWEN_BUFFER_STREAM=1` holds the entire repaired stream until
  `message_stop` and retries a dropped, timed-out or malformed stream once
  within the request deadline before anything reaches the client. Trade-off:
  no live token streaming in that session. Default behavior is unchanged.

### Truncated tool calls

- A `stop_reason=max_tokens` response whose trailing `tool_use` input JSON is
  incomplete now surfaces an explicit, actionable error ("retry with smaller
  tool inputs") instead of a broken tool block that the client reports as a
  misleading missing-parameter validation error.

### Client timeout alignment

- Setup writes `API_TIMEOUT_MS=900000` into both profiles so Claude Code
  outlives the adapter's 900-second request deadline during long thinking
  ramps (fixes "Request timed out … set API_TIMEOUT_MS" while the adapter
  holds or retries the first content block). Rerun setup to apply.

### Verification

- 57 fixture tests pass (9 new: thinking-only retries in both transports,
  no-tools hold, buffer-mode replay/retry/exhaustion, truncated-tool detection,
  thinking-mode argument forms, timeout alignment).
- Live on macOS, Claude Code 2.1.356: `doctor --live` in both modes, a native
  Read → Edit → Read exercise via `--thinking enabled`, a buffer-mode session,
  and a compaction-shaped `tools=[]` request returning a text summary. See
  [VALIDATION.md](VALIDATION.md). Mid-stream retry itself is fixture-verified;
  a live drop cannot be forced on demand.

## 2026-11-30 — Qwen 4 Max support, empty-completion recovery, compaction repair

### Empty-completion recovery

- ModelScope occasionally returns HTTP 200 with no content blocks; Claude Code
  then ended the turn silently (the "no visible output" deaths). The adapter now
  holds each repaired stream until the first content block: an empty stream is
  retried once within the request deadline and otherwise surfaces as an explicit
  502 "empty completion" error instead of a silent end. Upstream error events and
  normal streams are forwarded unchanged, and nothing is retried once content has
  reached the client. Non-streaming responses with empty content fail the same way.
- 48 fixture tests pass, including two new empty-completion regressions.

### Output cap raised to 16,384 in both modes

- The plain profile's 8,192-token output cap truncated large single Write calls
  mid-tool-input (`stop_reason=max_tokens`), dropping required parameters such as
  `file_path` and surfacing as InputValidationError loops. Both profiles now cap
  output at 16,384 tokens; the context reserve is 16,384 in both modes
  (983,616 client input at `--context 1000000`).
- Existing installs: rerun setup with the same key/context options, or edit
  `CLAUDE_CODE_MAX_OUTPUT_TOKENS` and `CLAUDE_CODE_MAX_CONTEXT_TOKENS` in each
  profile's settings.json, then restart sessions.

### Compaction recovery

- Preserve explicit no-tool requests when translating historical inline tool
  definitions, so compaction cannot accidentally restore executable tools.
- Separate user instructions from sibling tool results before forwarding to
  ModelScope. A live synthetic request reproduced an ignored trailing instruction
  and confirmed that separation restores it. Conversation files are not rewritten.
- Added regression coverage for empty tool catalogs, block order, image and
  tool-result preservation, and unchanged ordinary messages.

### Qwen 4 Max support

- `claude-qwen` now defaults to `Qwen-Ambassador/Qwen4-Max` on ModelScope.
- Setup upgrades the plain and thinking profiles and their model aliases,
  including subagents. It backs up replaced configuration and preserves existing
  skills, plugins, MCP registrations and conversation histories.
- Both launch modes now use the local compatibility adapter. Plain mode disables
  thinking while retaining stream repair, inline-tool translation and image
  bounds. Both modes keep the upstream key out of the Claude child process.
- Added `claude-qwen doctor --live --thinking` to verify thinking mode separately.
- Updated the installation and Qwen 3.8 upgrade instructions and removed the
  expired meetup registration offer. There is no automatic Qwen 3.8 fallback.

### Verification

- 43 fixture tests pass locally and in GitHub Actions on Python 3.10, 3.11 and 3.13.
- Live Qwen 4 checks passed on macOS with Claude Code 2.1.332: connection checks,
  Read → Edit → Read and session resume in both launch modes.
- A raw API image check passed, but the native Claude Read-image attempt did not
  complete during validation. Screenshot/browser image workflows and full-1M
  requests remain unqualified. See [validation details](VALIDATION.md).

Upgrade steps are in the [setup guide](README.md#upgrade-an-existing-qwen-38-installation).
Implementation: [PR #3](https://github.com/jensenloke/claude-qwen-modelscope/pull/3)
and [PR #4](https://github.com/jensenloke/claude-qwen-modelscope/pull/4), merged 30 November 2026.
No version tag or GitHub Release has been published yet.
