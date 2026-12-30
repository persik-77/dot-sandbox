# Provider policy and private testing

This changes local Provider policy only. The API remains authenticated, loopback-only Chat Completions. No MCP dependency. Use a disposable parent per trust boundary: local bindings cannot isolate what Dot can see inside one parent.

## Auto

Select `dot-auto` in the model field. A binding, client header or a request for automatic effort on a manual base model does not enable Auto. Existing manual presets, Thinking levels, client profile labels and tool execution contracts are unchanged. The legacy `Auto (6.2 Sol)` display name identifies a policy, **not** a verified model. `requested_*` is an instruction, not proof.

Only an exact standalone greeting, small two-operand addition/subtraction/multiplication, or listed unit question can use Dot directly. No tools, extra instructions, history, resume, attachments or title generation. Dot itself must emit a tagged, allowlisted `[Dot direct]` answer; the server does not supply a canned response. A numeric prefix must match the unique expected answer. Greetings wait for the full frame. Open-ended questions always require a helper.

Auto requests GPT-6.2 Astra with a deterministic RU/EN heuristic on the latest user text, not an extra model call. Stronger signals take precedence:

| Task | Requested effort |
| --- | --- |
| Short translation instruction | Low |
| Ordinary question / unknown | Medium |
| Code, implementation, comparison, structured output, tools, ≥1200 characters | High |
| Debugging, crash, traceback | XHigh |
| Architecture, system design | Max |
| Proof, security audit, multi-stage work, ≥8000 characters, images | Ultra |

Explicit title jobs remain High. Keywords can misclassify mixed-language, quoted or ambiguous tasks. Use an explicit manual model if the effort matters. A signed tool result cannot pick an effort by putting instructions into its output.

## Follow-ups

Keep a unique stable conversation binding, owner, client and parent. With storage enabled, submit the exact prior history followed by new messages, or use `X-Dot-Resume` with the last completion ID and just the new user turn. A neutral continuation can retain the previous Auto effort (`effort_source=bound-context` when it overrides classification). Only a matching stored settings digest can do this. No fuzzy lookup. A reference with incompatible settings fails with 409. With authorized full history, changed settings or a divergent prefix can launch a fresh helper (`resumed=false`, `context=fresh-history-or-settings-changed` when a previous context was available). A continuation must return the very same helper ID. A pending signed tool exchange requires exact history and settings.

Old image parts are skipped on exact continuation. A missing or mismatched context is not permission to re-upload historical images. A new active image is a new delivery. No automatic resend on lost confirmation, helper mismatch, timeout or interrupted stream. Check the original request and parent before any further action. Neither direct parent output nor auxiliary title jobs create resumable helper state.

## Explicit parent description, not native vision

Default Auto photos still require a trusted native route, approval and matching child receipt. No automatic downgrade. `image_transport` on Auto describes this default path, **not** the opt-in below. Without child telemetry a normal photo request still fails closed (422).

An operator may instead approve **one exact Auto request** for Dot to inspect normalized photos and describe them to the helper. This sends pixels to the parent. The helper is instructed to use the description, not to open files. The description may be incomplete or wrong. Use only a verified, dedicated, bound Browser parent. Do not put credentials in the request body or approval command.

1. Prepare and review the exact UTF-8 JSON bytes to be submitted, including ordered inline `image_url` parts in the last user turn. Use a single contiguous group of static PNG/JPEG/WebP data URIs with default detail. No URLs, files, `media073`, title tasks or pending inputs. Existing image and body budgets apply.
2. In the source root, fingerprint the approved bytes locally. Example with a private file and example IDs: `python3.11 -B provider/description.py --binding my-chat --request-id my-turn < approved.json`. Include `--client`, `--user` and `--resume` only when sending the corresponding `X-Dot-Client`, `X-Dot-User` and `X-Dot-Resume` headers. The binding is the resolved unique conversation ID. Use a fresh request ID for a new job.
3. For that dedicated foreground `provider serve` launch only, supply the returned digest as `DOT_AUTO_DESCRIPTION_SHA256` in the server environment. Do not persist it in a profile or service. The server removes it from its environment before starting the driver and consumes the grant before image preparation. Rotation also revokes it. The digest is not a bearer token. A client cannot grant consent via HTTP.
4. Send those same bytes once, authenticated as usual, with `X-Dot-Visual-Input: dot_description`, `X-Dot-Binding: my-chat` and `Idempotency-Key: my-turn` (and matching optional headers). Reformatting JSON changes the fingerprint. Do not automatically retry with another mode.

`dot.visual_input=dot_description`, `child_receipt=false`, `coverage=prepared`, null confirmed model/effort and buffered delivery distinguish this path. No photo result replay or image cache reuse. It does not certify that Dot read or transcribed the image. Keep the existing manual Astra path separate.

## OpenCode JSON

For fresh `run --format json` sessions, including `--pure run`, the launcher supplies `--title Dot` unless a title or session/attachment option already controls it. This avoids OpenCode 1.15.12's extra title completion before its first visible step. Explicit titles and resume options stay intact. The same stdout validator and timeout guard apply with `--pure` before or after `run`. Success needs visible text and a matching stop. Empty stdout, no observed step, a timeout or nonzero exit cannot trigger export. Existing explicit opt-in suffix recovery only applies to an exact unfinished observed step after exit 0. No automatic replay. A completed HTTP request could have been only a title; a post-answer client hang is not ruled out.

## Streaming evidence

Auto Browser text SSE is a relay (`stream_source=parent-dom`). The observer retains actual rendered snapshots, including the first answer text after an empty JSON content envelope during a slow reader pull. It never slices a finished answer to manufacture timing. A final-only source yields one content delta. Tool calls, structured output and Auto image jobs stay buffered. An aborted stream is not a stop.

`direct_helper_stream=unverified` is expected in the stock launcher. Client headers, DOM labels, and timing do not authenticate a child stream. The optional in-process `server.app(helper_probe=...)` is a passive, nonblocking trusted telemetry boundary, not a transport: its provider must independently authenticate runtime observations. Only bound plain text with matching owner, remote, job, turn, child, prefix and distinct final hashes can report `observed`. This does not switch the SSE source or confirm a model. No such authenticated adapter is shipped here. No private API, polling of private traffic, or live performance claim.

Offline checks: `test_auto_policy` covers policy, context, consent and evidence. `test_stream_events` runs the production observer under Node with fixture DOM mutations and an actual loopback SSE client that withholds the final mutation until it receives earlier deltas. `probe_oc.py` requires Linux, an isolated network namespace with only loopback, and local OpenCode 1.15.12. `--baseline` uses the unwrapped client; the default tests the launcher. Each invocation uses a fresh temporary profile and synthetic Provider driver, not a real Dot.
