# Verification

## Changing effort mid-session — 1 January 2027

Claude Code 2.1.358 on macOS with live `Qwen-Ambassador/Qwen4-Max`, using an
isolated profile and a log of each outgoing request.

- One interactive chat went `high` → `/effort low` → `/effort xhigh`. Budgets sent
  were 8,192, 4,096 and 12,288, each from the next message. A word given at `high`
  was recalled at `low`, and a Bash tool call completed at `xhigh`.
- A chat started with `--thinking low` changed to `medium` with `/effort`.
- `CLAUDE_QWEN_THINKING_BUDGET=6000` stayed at 6,000 with effort `high`, and
  `--thinking disabled` sent thinking disabled.
- Budget 12,288 on the counting puzzle below: three runs, mean 6,375 output tokens
  (3,897–8,845), no wrong answers. None reached the cap.
- 61 disposable-fixture tests pass.

## Thinking depth on ModelScope — 1 January 2027

Direct streaming requests to `Qwen-Ambassador/Qwen4-Max`, `max_tokens` 16,384,
on one counting puzzle with a known answer. Output tokens include thinking.

| Route and setting | Runs | Mean output tokens | Range | Wrong answers |
| --- | --- | --- | --- | --- |
| Messages, `budget_tokens` 1,024 | 3 | 1,028 | 1,027–1,029 | 1 |
| Messages, `budget_tokens` 4,096 | 4 | 2,567 | 1,332–3,172 | 0 |
| Messages, `budget_tokens` 8,192 | 3 | 3,944 | 3,703–4,182 | 0 |
| Messages, `budget_tokens` 15,360 | 3 | 7,588 | 2,519–15,363 | 0 |

- Messages ignored `output_config.effort`: a made-up value returned 200, and on a
  short coding prompt `low` and `xhigh` (three runs each) used similar output to
  no setting. A top-level `reasoning_effort` was also accepted with a made-up value.
- The Chat Completions route does validate `reasoning_effort`: a made-up value
  returned 400 with the accepted list, and `xhigh` used clearly more thinking than
  `low`. It rejects `reasoning_effort` together with `thinking_budget`. This
  launcher uses the Messages route, so its levels are budgets.
- 59 disposable-fixture tests pass, and a live `--thinking high` launch returned the
  exact marker.
- Limits: small samples, one puzzle, one day. The budget figures show that the cap
  is enforced, not how answer quality changes with depth.

## Stream resilience and thinking-flag rollout — 23 December 2026

- Claude Code 2.1.356 (matches the current npm latest), macOS, ModelScope
  `Qwen-Ambassador/Qwen4-Max`, 1M configured client window.
- 57 disposable-fixture tests pass, including nine new regressions:
  thinking-only retries (stream and JSON), no-tools usable-content hold,
  buffer-mode replay/mid-stream retry/exhaustion, truncated-tool detection
  (incomplete trailing tool only), launcher thinking-mode argument forms,
  and `API_TIMEOUT_MS` alignment.
- Live checks, all through the installed launcher:
  - `doctor --live` and `doctor --live --thinking` returned the exact marker.
  - `--thinking enabled -p …` performed a native Read → Edit → Read on a
    disposable file; the edit and read-back were independently checked.
  - A `CLAUDE_QWEN_BUFFER_STREAM=1` thinking session returned the exact marker.
  - A compaction-shaped live request (`tools=[]`, summarization instruction)
    returned thinking + text blocks and a 1,371-character summary with no tool
    call; the usable-content hold released on text as designed.
- Limits: a live mid-stream drop cannot be forced on demand, so buffer-mode
  retry is fixture-verified only. The thinking-only retry path is likewise
  fixture-verified; the live compaction-shaped request succeeded on its first
  attempt. Full-1M requests, native screenshot/image workflows and Linux/WSL
  remain unqualified as before. Claude Code 2.1.356 notes that its auto-mode
  classifier requires a Claude model; through this gateway auto mode stays on
  legacy behavior — use the default/manual permission mode.

## Qwen 4 compaction recovery — 26 November 2026

- Reproduced `summarization produced empty response` on a fork of an affected
  session. Qwen returned a tool call instead of summary text. Disabling thinking
  alone and requesting `tool_choice: none` did not resolve it.
- A small synthetic live request showed that a text instruction beside a
  `tool_result` was ignored. Splitting the same blocks into consecutive user
  messages returned the exact requested marker.
- The adapter now splits mixed tool-result/instruction messages and preserves
  explicit `tools=[]` instead of restoring tools from historical definitions.
- A full affected-history fork compacted successfully with thinking disabled
  during recovery, creating a saved summary of 18,428 characters. The recovered
  session then resumed successfully through the normal thinking-mode launcher,
  with 17,839 reported input tokens. The original session file was untouched.
- 46 disposable-fixture tests pass locally; `git diff --check` passes. GitHub
  Actions results are separate from these local checks. This check does
  not establish automatic compaction reliability for every upstream response.

## Qwen 4 Max migration — 26 November 2026

- Model: `Qwen-Ambassador/Qwen4-Max`, using ModelScope's international Anthropic
  Messages endpoint. macOS, Python 3.15.0, Claude Code 2.1.332.
- 43 disposable-fixture tests passed. New coverage includes Qwen4 as the setup
  default, removal of stale model aliases during an upgrade, preservation of
  existing resources/history, plain-mode inline-tool repair without thinking,
  local credential scoping in both modes, and both live-doctor mode selections.
- The repository's installer replaced an existing local launcher and upgraded
  both existing Qwen profiles to Qwen4. Profile instructions and MCP
  registrations were checked unchanged. Skills, commands and histories were
  retained; no account credential or private profile was added to this repo.
- Both installed launch modes passed `doctor --live`, then native
  Read → Edit → Read exercises on disposable files. Changed contents and
  unpredictable fixture markers were independently checked.
- New sessions in both modes were resumed through the installed launcher and
  successfully read back the expected fixture markers. An initial resume test
  accidentally inherited its Python driver's stdin; it was discarded and
  rerun with isolated stdin and bounded turns.
- Plain-mode transcripts contained no thinking blocks; thinking-mode transcripts
  contained thinking blocks. Both modes now use the same compatibility adapter.
- A small synthetic image returned the correct code and color through the raw
  Anthropic endpoint. A native Claude Read-image attempt did not complete during
  its bounded observation and was stopped; native screenshot/browser image
  workflows are not qualified by this migration. No full-1M request was run.
- Live requests used an existing authorized account. Fixture CI uses no provider
  credentials; its GitHub result must be checked separately.

# Earlier verification — 26 October 2026

## Portable package, disposable home on macOS

- Python 3.15.0; 2.1.310 (Claude Code).
- Setup discovered the actual Claude executable, created both profiles, and stored credentials only in a temporary private home.
- 29 fixture tests passed: SSE repairs, tool fragment ordering, auth/origin/limits, deadline/cleanup behavior, executable discovery, isolated profile creation, key-file mode, credential scoping, and reconfiguration.
- Optional Brave MCP 2.1.4 and Chrome DevTools MCP 1.12.0 installed through the public commands; native Claude MCP checks reported both connected. DevTools verification stopped at process/tool registration and did not launch/control a browser.
- Both normal and thinking portable launches called Brave web search through MCP, returned official documentation URLs, and exited successfully.
- Normal mode emitted no thinking deltas; thinking mode emitted 14. Both reported contextWindow 1000000. That verifies the declared client window, not a full million-token provider request.
- Original private adapter integration had also passed live Read/Edit/final-answer exercises on two Macs. That historical check does not prove every packaged feature or third-party service.

## Limits of these checks

News search is configured but not separately live-tested. Browser automation itself, native Claude in Chrome login, Linux/WSL live-provider runs, and other account/model entitlements were not validated. Claude in Chrome is documented as unavailable to this ModelScope API-key session. No credentials, private profile snapshots, browser cookies or session transcripts are included.

The GitHub workflow runs fixture tests only, without provider secrets. Check its actual run before treating CI as passed.

## Context-clamp and image-budget verification — 27 October 2026

- Trigger: a live thinking session (Qwen3.8-Max, 1M client window) died with gateway
  `400 InternalError.Algo.InvalidParameter: Range of input length should be [1, 983616]`
  after six base64 screenshots (~1.65M chars) accumulated in history; the session was
  unrecoverable because `/compact` also requires a full-history request.
- Fix 1: setup now writes `CLAUDE_CODE_MAX_CONTEXT_TOKENS = window − profile output cap`
  (983,616 / 991,808 at `--context 1000000`) so compaction triggers before the gateway cap.
- Fix 2: the thinking adapter elides base64 image blocks over 120,000 chars into an explicit
  downscale-instruction placeholder before forwarding upstream.
- 31 fixture tests passed on macOS (Python 3.15.0), including the two new image-budget tests
  and the updated setup clamp assertion. No live provider request was used.

## Inline tool changes — 28 October 2026

- Trigger: Claude Code sent a system notice containing named `tool_addition`
  blocks. ModelScope rejected the block union with 422. Retries retained the
  incompatible block in history.
- A minimal synthetic request reproduced the provider's 422. The same request
  through the deployed translation returned HTTP 200 with a message response.
- On the Mac Mini (Python 3.14.7), the original affected notice and its two tool
  definitions also returned HTTP 200 through the patched adapter. The private
  transcript was not edited or added to this repo. This was a reduced request,
  not a replay of the entire conversation or a resumed interactive session.
- The portable suite passes 39 fixture tests on macOS (Python 3.15.0), including
  eight inline-tool cases: a late system notice, definitions/removal/readdition,
  unchanged ordinary history, token counting, unresolved references, malformed
  or unsupported descriptors, schema replacement, and preservation of unrelated
  blocks. Fixtures use no provider credentials.
- CI now includes the minimum supported Python 3.10 as well as 3.11/3.13, and
  permits manual workflow runs. Its result must be checked separately.
- Scope: thinking-mode adapter only. Translation flattens current tool
  availability; Anthropic's historical visibility/cache semantics, arbitrary
  future block types and direct-mode feature parity are not established.
