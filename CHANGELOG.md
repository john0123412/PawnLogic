# Changelog

All notable changes to PawnLogic are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

---

## [Unreleased]

### Added
- Mode profiles: `ctf` (default) and `pentest` presets bundle the visible
  skill packs, default shell permission mode (`ctf` / `strict`), prompt
  guidance, workspace layout, and preferred phases. Switch with
  `/mode <name>`, list with `/mode list`, start one run with
  `pawn --mode <name>`, or set `PAWNLOGIC_MODE`; resolution order is
  `--mode` > `PAWNLOGIC_MODE` > persisted `~/.pawnlogic/mode.json` >
  `ctf`. Custom presets and built-in overrides live in
  `~/.pawnlogic/modes/<name>.json`. Switching resets permission to the
  preset default, so `auto` never carries across a switch; the historical
  output toggle is now `/mode debug` / `/mode user` (bare `/mode` shows
  the active profile). The penetration-testing skill packs return as the
  `pentest` mode asset set, export-ignored from release archives as
  before; shared packs stay visible in both modes and user-installed
  packs stay available in every mode.

### Breaking
- The maintainer plans and notes under `docs/plans/`, `docs/agents/`, and
  `docs/runbooks/` moved out of the repository, and both READMEs were
  shortened around the CTF-first default mode.
- Bundled preset providers and model aliases were removed. Configure your
  own endpoint with `/provider add` using one of the three supported API
  formats (OpenAI Chat Completions, Anthropic Messages, OpenAI Responses).
  Installs that only have a legacy `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, or
  `ANTHROPIC_API_KEY` and no custom provider configuration are migrated
  automatically on first start: equivalent provider/model entries are
  written to `~/.pawnlogic/custom_providers.json` and activated, so the
  existing key keeps working. Existing custom provider configuration is
  never modified by the migration.
- `/ctf` commands now operate on a per-challenge directory under the
  current working directory (`README.md`, `memory.md`, `writeup.md`,
  `ctf.json`, `evidence/`, `scripts/`, named `<type>-<name>` when the type
  is known) instead of the internal session workspace. Existing challenge
  directories are not renamed and existing files are not overwritten.

### Security
- Permission modes (`strict` / `ctf` default / `auto`, via `/permission`)
  are per-session operator decisions: `permission_mode` is no longer stored
  in session snapshots, and loading an older snapshot strips it, so `auto`
  never silently re-arms itself on load.
- Host fetch authorization is separate from container egress:
  `PAWNLOGIC_DOCKER_EGRESS_ALLOW` scopes disposable-container egress only
  and no longer authorizes host-side fetches. Host targets are declared
  with `PAWNLOGIC_CTF_TARGETS`, and loopback is allowed only when a
  loopback target is explicitly listed there. A DNS answer mixing an
  authorized loopback address with a link-local/reserved address is denied.

### Docs
- AGENT.md's Documentation Synchronization Policy gains a verify-before-you-
  write rule: factual doc claims (model names/IDs, dates, access tiers,
  versions, benchmarks) require a web search of the provider announcement
  plus a cross-check against the repository before landing, and gated or
  cyber-tier models stay out of the built-in alias list.

## [0.4.9] - 2026-11-21

### Security
- Dependency floor raised to `opentelemetry-api>=1.45.2`. The OpenTelemetry
  Python API up to 1.45.1 (pulled in transitively by the `mcp` dependency)
  parses `traceparent` values in quadratic time, so a carrier holding
  attacker-controlled data can stall the process (ReDoS, CVE-2026-126360);
  1.45.2 bounds the parsing work. The floor excludes every vulnerable build.
- Tool-call argument previews, shell failure logs and raw tool_call debug
  records are redacted now. `preview_tool_arguments` — the single source of
  the durable `audit_*.jsonl` args field, the failure-DB/GSA summaries and the
  in-session tool preview — redacts credential-like content through
  `redact_command` before truncation, with the argument key attached so
  `token=`/`--api-key=` shapes match; model-controlled keys that themselves
  look like secrets are redacted too. `run_shell` failure paths (non-zero
  exit, timeout, spawn error) and the terminal `⚡` announce in both
  `run_shell` and `run_interactive` log/show the policy-redacted command and
  a redacted stderr excerpt instead of raw input; the debug-mode raw
  tool_call log (now the module-level `_log_raw_tool_calls`) redacts args the
  same way. A raw failed command with an embedded `OPENAI_API_KEY=…` or
  `sk-…` used to land unredacted in the plaintext log file and audit JSONL.
- `redact_command`'s sensitive-word pattern no longer misses compound key
  names: `\b` cannot sit between `_` and a letter, so `OPENAI_API_KEY=`,
  `MY_TOKEN=` and `session_token=` passed through unredacted while bare
  `token=` was caught. The lookbehind guard still leaves lookalike
  identifiers (`notatoken=`, `tokenize=`) untouched. A follow-up audit
  found one more gap: a quote between key and separator defeats a bare
  `[: =]` match, so JSON tool-arg shapes (`{"api_key": "..."}`) and
  nested reprs (`auth={'token': '...'}`) leaked into the debug log and
  preview sinks. The pattern now allows optional quotes around the
  separator; all previously covered shapes redact byte-identically. The
  follow-up audit also flagged key-name gaps (bare `pass`, separator-glued
  compounds like `db_pass=`, camelCase humps like `authToken=`) and
  key-less secret shapes (JWTs, `Bearer` header credentials, URL userinfo
  `scheme://user:password@host`). The key-start boundary now accepts a
  camel hump or an explicit separator (glued lowercase words like
  `notatoken=` stay benign), the word list gains bare `pass`, and the
  known-secret patterns add JWTs, Bearer header credentials and URL
  userinfo credentials — placeholder prose and credential-free URLs
  (`example.com:8080`, `ssh://git@host`) stay untouched.

### Fixed
- MCP tools are discovered again under `mcp` 2.3.0. That SDK release renamed
  `Tool.inputSchema` to `Tool.input_schema`, so every tool raised
  `AttributeError` during registration: servers still reported "online" but
  `0 tool(s) discovered`, silently disabling playwright, filesystem, tavily
  and every other configured server. Registration now reads the schema
  through a helper that accepts both field names, keeping the `mcp>=2.2.0`
  floor working.

## [0.4.8] - 2026-10-26

### Added
- `/provider plan <name> [on|off]` switches the plan protocol for a custom
  provider (`"plan_protocol": false` in `custom_providers.json`; absent or
  `true` is the previous behavior, and built-in providers cannot be switched).
  A model that treats writing the `<plan>` as the action it was asked for
  answers a request with a plan and no tool call: on one such provider the
  same first request was plan-only 2 of 2 times as built and 0 of 2 times with
  the Execution Protocol section removed, and one of those replies was a native
  tool call. With the protocol off that section leaves the system prompt (it
  also holds the text-fallback `<tool_call>` format and the long-output rules,
  so a provider that needs the text fallback should keep it on), the GSA
  conflict warning and the anti-loop notices stop asking for a `<plan>`, and the
  plan guard flags, annotates and counts nothing in either `/planguard` mode --
  the setting outranks the mode, and `/planguard` says so. A reply that is only
  a plan is still retried. The system prompt is rebuilt when a model switch or
  a toggle on the current provider changes the setting, and stays byte-stable
  otherwise. `/provider plan <name>` shows the current state; built-in names are
  refused and no config entry is ever created, as for `/provider effort`.

### Fixed
- The terminal no longer floods when a model repeats itself. A weak model asked
  for a final answer sometimes loops on one sentence until it fills the whole
  output budget (one reply was 37 KB, a sentence repeated 52 times, the full
  8192-token cap). A streaming guard now stops reading as soon as a substantial
  line recurs too often, or the recent window is too repetitive, keeping the
  useful prefix, marking the reply, and closing the request so the rest is not
  billed. `PAWNLOGIC_STREAM_LOOP_GUARD=0` disables it.
- An answer that quotes the `<plan>` tag is no longer rendered as a plan. The
  stream renderer opened a plan at any `<plan>`, so an answer explaining the
  plan protocol -- the tag inside a code block, mid-line -- printed a
  "[plan start]" line in the middle and the rest of the answer dim gray, like
  the thinking stream. A `<plan>` now opens a plan only outside code and at the
  start of a line or directly followed by a plan sub-tag; replayed over the 421
  stored replies containing the tag, the 419 real plans render as before.
- `/chat view` no longer prints a stored tool result's escape sequences to the
  terminal. A `run_shell` result now keeps them for the model, and the tool
  preview printed them raw in readline mode (an OSC 52 clipboard write or a
  screen clear in a command's output reached the terminal). The preview strips
  them; the stored content is unchanged.
- A reply that is a tool call written as text no longer ends the turn as if it
  were the answer. A model that wrote its call in a dialect the extractor does
  not know (DeepSeek DSML tokens, Qwen `<function=...>`, a provider's
  `<xyz_tool_call>` tags, a bare or fenced JSON call) used to finish the turn
  with nothing executed and the markup printed as the answer. Such a reply now
  takes the same bounded ladder as a plan-only one -- `tool_choice="required"`,
  then `"none"` asking for a direct answer, then the turn stops -- with a nudge
  saying the call was written as text and must go through the tool interface;
  the reply and the nudge are removed when the turn fails. Detection looks at the
  shape only: a tag pair, a `<function=` block or a JSON call must end the reply
  and name a tool the request offered, fenced and inline code are ignored, and
  prose or an explanation of the format never matches; no dialect is parsed or
  executed. A call cut off before its closing tag is not recognised.
- `prune_zombie_skills` no longer deletes category headers. It split the archive
  on `## ` only, so removing the last skill under a `# ` category also removed
  the next `# ` category's header and the note under it from
  `global_skills.md`. It now uses the same boundaries as retrieval and removes
  skill blocks only.
- Recovery from a plan-only reply now changes the request instead of repeating
  it. A reply that is only a `<plan>` used to be answered by re-sending the
  identical request plus a sterner user message, which recovered once in nine
  tries in the session that exposed this (14 requests, one tool call). The next
  request now carries `tool_choice="required"`; if that reply is plan-only too,
  the one after it carries `tool_choice="none"` and asks for a direct answer or
  one clarifying question; a third plan-only reply stops the turn as before, and
  any other reply restores `auto`. A provider that refuses the value with
  HTTP 400/422 gets one retry as `auto` and is not sent that value again for the
  session; an empty reply to a recovery request is retried as `auto`. The
  Anthropic payload now maps `required` to `{"type": "any"}` and `none` to
  `{"type": "none"}`. The recovery lines say what the next attempt does.
- A turn that fails after recovery began no longer poisons the turns after it.
  The plan-only replies and `[SYSTEM: PLAN_ONLY_*]` nudges stayed in the history
  for good, so the next request showed the model its own plan-only replies as
  the pattern of the conversation. They are now removed whenever the turn ends
  unsuccessfully: the limit, a plan-guard hard stop, the iteration limit, a
  provider error (that rollback used to pop the nudge instead of the prompt),
  an interrupt, or a cancelled stream. Executed tool batches stay, a turn that
  recovered keeps its plan and nudge, and no limit marker is written. `undo`
  after an interrupted recovery now returns the prompt you typed, not the text
  of a recovery nudge.
- Messages the framework injects are no longer counted as turns. Three real
  prompts with recovery nudges counted as ten turns and fired the history
  summary early (threshold 8), and the budget trimmer could protect a nudge as
  the "last turn" instead of the question. Plan corrections, recovery nudges, the
  empty-response notice, anti-loop hints, logic refresh, and urgent mode now
  share one predicate (`core/synthetic_messages.py`).
- Retrieval no longer injects an unrelated skill into every prompt. The GSA
  ranking kept its best block even when nothing matched, and its tokenizer
  yields no tokens for Chinese, so every Chinese prompt carried the archive's
  first skill, on every turn. No overlap now means no block, and the legacy
  knowledge search returns nothing instead of the newest rows for a query with
  no keyword. A `# ` category header (and its note) is no longer glued to the
  tail of the skill above it; a `# ` shell comment inside a code fence still
  does not cut its skill.
- What the model is shown of a tool result no longer depends on the UI mode. In
  the default user-friendly mode every result was head/tail-trimmed to 60 lines,
  and `list_dir` listed dot-directories first, so a 90-entry home directory
  reached the model without any of its ordinary directories and the model
  concluded there was no project. Only file reads, program/shell output, and web
  content keep head/tail trimming; everything else is cut by the character
  budget, and `list_dir` now lists hidden entries last. ANSI color codes are
  stripped from tool results before they reach the model, including delegated
  workers -- except `run_shell`, whose escape sequences are kept: CTF
  challenges hide data in them (concealed text, cursor moves that overwrite what
  a terminal shows, OSC titles).
- Output moving into the scrollback no longer flashes the screen. It went
  through Prompt Toolkit's `run_in_terminal`, which reached the terminal as
  five or six separate writes -- erase the block, switch the TTY to cooked
  mode, write the rows, reset, ask for the cursor position, redraw -- and the
  terminal showed the erased block between them. Each flush is now one
  history frame (ADR 0015, modeled on Codex's TUI): the erase, the rows, and
  the repaint leave as a single write wrapped in synchronized-update mode
  (DEC 2026), which Windows Terminal, kitty, WezTerm, iTerm2, foot, Ghostty,
  and Alacritty present atomically and other terminals ignore. No cursor
  query or cooked-mode switch happens per flush, a resize repaint is one
  write too, the composer keeps its row when history is added, and the
  undelivered half of a colored span keeps its color in the live viewport.
  With flushes atomic, the 2-second batching interval drops to 0.1 s.
- The live terminal no longer flickers while idle. The 250 ms status ticker
  repainted unconditionally, and Prompt Toolkit hides and re-shows the cursor
  on every render even when nothing on screen changed, so after each answer
  the host received four cursor hide/show cycles a second. A tick now repaints
  only when the toolbar or queue-preview text differs from what was last
  painted: an idle terminal writes nothing, and a running Turn repaints once
  per elapsed-second change instead of four times a second.

## [0.4.7] - 2026-10-25

### Fixed
- Colored text no longer changes color when it moves into the scrollback.
  The host flush stripped every escape sequence, so dim `🧠 [thinking]` text
  and the green `▶ You >` echo were gray or green in the live viewport and
  turned default-colored each time the 2-second debounced flush wrote them
  out — visible as text flickering between colors. The flush now keeps SGR
  color codes (cursor, erase, and OSC sequences are still dropped), re-opens
  a color left open by an earlier flush, closes it at the end of each write,
  and the CJK pre-wrap gives color codes zero width.
- A completed answer no longer appears twice in tmux scrollback. When more
  output arrived inside one 2-second host-flush window than fit on screen,
  the live viewport grew to the full terminal height, so its top row was the
  screen's top row. The `run_in_terminal` erase then ran from the home
  position, and tmux's default `scroll-on-clear` kept that viewport in the
  scrollback before the flush wrote the same answer again. The inline block
  now always leaves the top row free, so the erase never starts at home.
  Reproduced on the published 0.4.6 in a real tmux 3.4 pane with a
  fast-streaming local provider; clean with `scroll-on-clear off` or after
  this fix.
- The Esc edit-and-replace PTY regression now waits for the recovery-prefill
  callback instead of matching the recovered text in the PTY stream. That
  text was already echoed by the original submission, so the match could
  return before the prefill ran and let typed keys interleave with it — the
  flake that failed the first v0.4.6 publish attempt (#221). The test now
  appends to the prefilled draft and asserts the combined text, so it fails if
  the prefill stops landing in the composer; the old Ctrl-U form passed either
  way. Terminal runtime behavior is unchanged.

## [0.4.6] - 2026-10-24

### Security
- Raised the `mcp` dependency floor from `>=1.0` to `>=2.2.0`. MCP Python SDK
  1.9.1–2.1.1 has an OAuth-discovery flaw (Cycode disclosure, 2026-09-28,
  CVSS 7.5): a malicious MCP server could capture the client secret,
  authorization code, and PKCE verifier by advertising an attacker-controlled
  token endpoint during OAuth discovery, enabling account takeover. Fixed
  upstream in 2.2.0 and the 1.x backport 1.30.0; the `>=2.2.0` floor excludes
  every vulnerable build (`>=1.30.0` alone would still admit 2.0.x–2.1.x).
  Supersedes #218.
- Raised the `python-dotenv` dependency floor from `>=1.0` to `>=1.2.2`.
  Earlier builds follow symlinks in `set_key`/`unset_key`, allowing an
  arbitrary file overwrite (CVE-2026-28684, GHSA-mf9w-mj56-hr94). PawnLogic
  does not call either function, but the old floor still let a fresh install
  resolve a vulnerable build.
- Upgrade recommended for every earlier release: run
  `pip install --upgrade pawnlogic` or re-run the one-line installer.
  `SECURITY.md` now supports only the latest patch release and marks 0.3.0
  through 0.4.5 as upgrade-recommended; the README Quick Start carries the
  same notice.

### Changed
- Built-in model registry synced with the providers' published model lists
  (checked 2026-10-14). `ds-v4-flash` now requests `deepseek-flash`
  (DeepSeek V4.1 Flash); DeepSeek lists `deepseek-v4-flash` as a retired
  legacy name it still accepts. `claude-opus`, `claude-sonnet`, and
  `claude-haiku` now point at `claude-opus-5-5`, `claude-sonnet-5-5`, and
  `claude-haiku-5-5`, and a new `claude-fable` alias targets
  `claude-fable-5-1`. Model descriptions note OpenAI's published shutdown
  dates for `o3`, `gpt-4.1`, and `gpt-5.4-nano`.
- README model tables gain a short "Use" column.

### Added
- Built-in `gpt-6-astra`, `gpt-6.1-sol`, and `gpt-6-luna` aliases. OpenAI
  supports their tool calling only on the Responses API, so a model entry may
  now declare its own `api_format`; these three send Responses requests to
  `https://api.openai.com/v1/responses` with `OPENAI_API_KEY`, while the other
  OpenAI aliases keep Chat Completions. Effort follows each model's published
  ladder: Astra and 6.1 Sol accept `low` to `max` (no `none`), Luna also
  accepts `none`.

### Fixed
- Effort `off` is no longer sent to DeepSeek as `reasoning_effort: "none"`.
  DeepSeek's effort mapping table lists no `none` for the chat-completions
  format, so `off` now applies only its local limits for DeepSeek models.

## [0.4.5] - 2026-10-14

### Security
- Host-egress review artifacts bind every nftables packet rule to the approved
  bridge interface. Conntrack deletion and verification require an explicit
  original-direction zone and cover all outbound flows from each approved
  source, including destinations outside the allowlist. A future executor must
  prove exclusive zone/source ownership and quarantine before deleting flows;
  these simulated artifacts still do not install or activate a host filter.

### Fixed
- `/think`, `/cd`, and `/file` receive their whole argument. The slash parser
  splits `verb arg rest`, so `/think explain why it fails` sent only
  `explain`, and `/cd My Dir` tried to open `My`.
- The `/setkey` wizard offers exactly the built-in providers (DeepSeek,
  OpenAI, Anthropic) with their real model aliases, and says when
  `/provider activate <name>` is needed. It previously offered providers that
  do not exist, reported success, and left `/model` empty, while omitting
  OpenAI entirely. Custom endpoints are pointed at `/provider add`.
- `/worker <alias>` accepts mixed-case fetched aliases such as
  `Qwen/Qwen3-235B-A22B` instead of lowercasing them into an unknown model.
- Effort alias completion hints (`/low` … `/ultra`) are generated from the
  live presets; they showed stale character-era context budgets.
- `/provider list` and the provider panel label `responses`-format providers
  from the format registry instead of calling them OpenAI.
- Interactive `/provider add` validates the provider before writing its key
  to `.env`, and derives a parseable key variable (`my relay` ->
  `MY_RELAY_API_KEY`) shared with the provider panel.
- `/help` lists every built-in command, including `/skills install`,
  `/provider effort`, `/provider remove`, and `/ctf init`/`solved`.
- `install.sh` prints the missing-venv error as colored text instead of
  literal escape sequences.
- The vision tool's no-model error and the generated `.env` template no
  longer point at nonexistent built-in providers or the unused
  `LOCAL_API_URL` variable.
- Workspace backup restore additionally applies the stdlib `data` extraction
  filter where available, on top of the existing member validation.
- The Esc-cancellation PTY regression waits for recovery prefill to settle
  before clearing the draft and submitting a queue command. Cancellation
  deadlines and queue assertions are unchanged; terminal runtime behavior is
  unchanged.

## [0.4.4] - 2026-10-08

### Added
- A read-only host-egress prerequisite CLI and stage-one runbook. Missing
  administrator access or conntrack blocks real backend verification; the
  report never claims activation readiness or matrix passes and installs no
  privileged helper or sudoers grant.
- ADR 0014 and a review package for the separately authorized host-managed
  transparent TCP/UDP filter (`tools/host_egress_helper.py` with simulated
  backend tests): operation-bound policy schema, candidate rules for the
  Docker-supported `DOCKER-USER` chain (iptables, with an ip6tables mirror)
  and an owned `inet pawnlogic_egress` table (nftables), dry-run output,
  conntrack revocation and rollback commands, plus the required
  traffic-path-to-hook matrix. Nothing is installed, registered as a tool,
  or executed; unknown backends deny activation, and applying anything to
  the host firewall requires separate owner authorization and the backend
  verification matrix to pass first. Post-merge independent review hardened
  the package: link-local and cloud-metadata destinations are hard-denied at
  policy time, rules insert at the top of `DOCKER-USER` drop-first (a
  pre-existing owner RETURN rule cannot shadow them), nftables rollback
  flushes the chain before deleting it, and every verification command
  branches on the query itself so a failing or unauthorized check reports a
  containment failure instead of a false success. Complete-table nft queries
  and pipeline-free iptables snapshot checks also prevent false cleanup
  reports after query errors or SIGPIPE. The hard-denied metadata set includes
  `100.100.100.200` and its IPv4-mapped IPv6 spelling.

### Security
- Host-egress candidate state allowances are REPLY-only on both backends;
  pre-existing original-direction connections cannot bypass destination pins
  merely by being established. IPv6 scope suffixes are rejected before command
  artifact generation. The review package remains uninstalled.
- Airlock installer workers claim admission atomically against expiry and
  operation generation changes, so a worker queued until after expiry cannot
  use a stale main-thread check to start installation. Already-admitted
  remote Docker work still requires watchdog containment; unresolved cleanup
  is reported explicitly.
- Network Policy classifies IPv4-mapped IPv6 by its effective IPv4 address
  before metadata/special-address checks, so explicit scope authorization
  cannot allow a mapped cloud metadata endpoint. Original address forms remain
  available for scope matching. Literal and DNS-snapshot regressions cover
  policy denial before the scoped proxy can dial.
- Airlock package installation validates the operator egress declaration before
  running, including already-bridged containers. A failed temporary disconnect
  now overrides installation success, revokes tool access, and kills the
  container (forced removal fallback). If daemon cleanup also fails, the tool
  explicitly reports that the container may remain running and needs manual
  cleanup. Attachment failures also trigger cleanup because a daemon response
  can be lost after connecting; confirmed offline containers are preserved.
  This lifecycle cleanup is separate from destination enforcement; configured
  operator scopes now deny Airlock installs.
- Airlock installs on offline containers are rejected up front: a
  compatibility guard refreshes the container and verifies its actual network
  membership before any attach or install. Offline containers (membership
  `none` or unattached at check time, regardless of creation mode) and
  containers with unverifiable network state are denied without connecting or
  executing the installer — the Docker daemon cannot attach none-created
  containers to bridge afterward — and the container is preserved unchanged.
  The rejection never suggests host networking or scope relaxation.
- Airlock installs now run under a hard operation deadline
  (`timeout_seconds`, integer 1–300, default 120) that covers the temporary
  attach, `apt update`/install and `pip` as one budget and is enforced by an
  independent watchdog thread rather than client timeouts; the installer call
  and the owned-network disconnect are bounded waits, so a stuck Docker SDK
  request cannot outwait containment. Per-container serialization is acquired
  before the bridge-membership ownership decision, so a concurrent
  operation's temporary attachment cannot be mistaken for a pre-existing one,
  and the per-container lease is held until network cleanup completes — the
  deadline and serialization span the whole Airlock lifecycle. Operations'
  watchdog callbacks are bound to an operation generation, so a late timer
  cannot kill its successor. Expiry revokes the tool handle before
  terminating the container (forced removal fallback), removes the owned
  bridge attachment, and reports unresolved cleanup as a containment
  failure — a timed-out persistent container does not survive, and
  completion racing the deadline still reports containment instead of
  success. A hung attach that completes after the deadline never hands the
  operation to the installer, and the disconnect-failure containment
  (kill/forced removal) is itself a bounded wait, so no failure path can
  outwait the deadline window. Invalid timeout values are rejected before
  any daemon interaction; configured operator scopes continue to deny
  Airlock installs.
- `pwn_container` gains a read-only `preflight` action for PawnLogic-labelled
  containers: it reports running containers that still have network access
  (bridge, host, user-defined or unknown membership) and explains that
  enabling an operator scope does not quarantine them. Missing or ambiguous
  daemon state is reported as unknown, never as safe; the report never
  mutates a container, and stop/destroy remains an explicit owner action.
- One-shot `run_code_docker` containers are hardened by default: read-only
  root filesystem (relaxed only when `install_deps` must write site-packages),
  tmpfs `/tmp` and `/run`, `cap_drop=ALL`, and a user matching the host uid:gid
  (non-root when the host uid is nonzero). Missing host IDs and dependency
  installs retain the image user unless an explicit user is supplied.
  `container_user='root'` explicitly selects root, and persistent containers keep
  the image default user and capabilities for in-container debugging. The
  hardening defaults are merged inside the `spawn_container` choke point
  after the caller-kwarg deny check, so tool arguments can never inject or
  supply raw hardening kwargs. Trusted Python callers may explicitly override
  read-only/tmpfs defaults, as dependency installation requires.
- Operator-scoped disposable Python HTTP/CONNECT runs now enforce targets:
  `PAWNLOGIC_DOCKER_EGRESS_ALLOW` makes an authorized bridge request use
  `network=none` with a read-only Unix relay to a host proxy. Explicit hosts
  resolve once; numeric IP/CIDR scope and Network Policy hard denials are
  checked before numeric-only dial. Direct network sockets have no route.
  Fixed/chunked uploads stream up to 64 MiB per request; headers/trailers,
  concurrency and operation duration are bounded. CONNECT permits opaque
  TCP to approved targets/ports. Setup fails closed, expiry/cleanup revokes
  sockets before removal, and cleanup errors are explicit SECURITY BLOCKs.
  Scoped networking requires Unix, built-in Python, non-root numeric UID:GID,
  no additional mounts/dependencies and timeout 1–300 seconds; host, persistent
  exec/connected create and Airlock are denied under scope. Offline runs and
  unmounted offline creation remain available. Unscoped bridge/host grants
  remain capability-only; transparent TCP/UDP enforcement is a separate phase.

### Changed
- Phase whitelists now expose five registered tools aligned with the documented
  workflows and GSA tooling (`read_file_lines`, `git_op`, `analyze_local_image`,
  `audit_payload`, `delegate_task`), so the model receives their schemas
  instead of having to hallucinate names.
- Removed orphaned tool modules and their tests (`lsp_lite`, the 0.3.7 PTY
  replay harnesses, `acceptance_post429`, `ptk_client`), dead config surface
  (`DOCKER_IMAGES`, `NORMAL_CONFIG`, `WEB_STRATEGY`,
  `PAWNLOGIC_DEFAULT_MODEL`), and two unreferenced provider-stream fixtures;
  the typed island is now 54 modules.
- Clarified the authorized CTF plaintext HTTP workflow in tool guidance and
  bilingual documentation: use disposable, resource-limited Docker containers
  with explicitly authorized bridge networking, without relaxing the browser
  proxy. Unscoped bridge authorization remains capability-level; configured
  operator scopes use the offline HTTP/CONNECT transport described above.

## [0.4.3] - 2026-10-05

### Security
- Docker network modes are restricted to `none`, `bridge`, and `host`:
  container-sharing modes (`container:<id>`) and unknown modes are rejected
  before the Docker SDK is called, regardless of `allow_network`, by both the
  execution-plan validator and the tool-level gate; the tool schemas carry the
  matching enum.
- Browser HTTP/HTTPS transports use a mandatory loopback policy proxy with
  policy-time DNS pins. Both Chromium paths disable HTTP/2 and QUIC, force
  loopback through the proxy, request Service Worker blocking, and restrict non-proxied
  WebRTC UDP. Context guards are a second layer; missing proxies or failed
  setup fail closed, including swallowed Scrapling setup exceptions and every
  retry. Private grants preserve confirmed pins and operation tokens, and
  scope exit/stop revoke established sockets. Plain HTTP forwards one framed
  request, strips proxy/hop-by-hop headers, and rejects chunked uploads,
  upgrades, `Expect`, and bodies over 8 MiB. CONNECT preserves TLS bytes and
  checks destination authorities; it does not inspect encrypted content.

## [0.4.2] - 2026-10-03

### Changed
- Built-in model documentation now lists each alias alongside its real model
  ID and provider.

### Fixed
- Closed the remaining DNS-pinning audit gaps: policy-time pins survive proxy
  redirects, and denied URLs do not trigger DNS lookups or repeat resolution.

### Security
- DNS-rebinding TOCTOU closed for policy-gated fetches (issue #177): the
  network adapter now resolves a URL's host exactly once at policy-check
  time and the urllib connection layer only dials those pinned addresses —
  a DNS record that changes between the check and the connection can no
  longer steer the socket (e.g. to a cloud-metadata address). Syntax and
  unconditional target denials happen before DNS, and a failed lookup is not
  retried at connect time. Connections without a pin record fail closed;
  pinned TLS keeps SNI and certificate validation on the original hostname.
  Proxy-routed redirect hops use the proxy path, while every direct redirect
  hop gets its own policy-time pins.
- Docker privilege flags are now denied by explicit policy (issue #177):
  `privileged`, `cap_add`, `cap_drop` and `security_opt` are rejected in
  tool arguments with a SECURITY BLOCK, and every container creation
  funnels through `_spawn_container()`, which raises `PermissionError` when a
  forbidden kwarg is present, so none of these kwargs can reach the Docker SDK,
  including under `python -O`.
- Airlock package installation now requires explicit network authorization
  (issue #177): `tool_install_package` grants temporary bridge egress, so
  it now goes through the same `_check_network_policy` gate as the other
  container tools — `allow_network=true` or
  `PAWNLOGIC_DOCKER_ALLOW_NETWORK=true` is required for every install call,
  because apt/pip itself causes outbound traffic even when the container
  is already attached to bridge.
- MCP tool results now carry provenance (issue #177): every result is
  prepended with a model-visible attestation header (server, transport,
  per-call id, content/config/command sha256), and the structured
  `MCPToolProvenance` is recorded in the tool result envelope metadata,
  so a result can be tied back to the MCP server that produced it.
- Delegation now enforces a tree-wide budget ceiling: the outermost
  `delegate_task` in a context creates a shared `BudgetLedger` from its own
  budget and nested delegations draw from the same pool, so a delegation
  tree can no longer mint a fresh full budget at every level (#177).

## [0.4.1] - 2026-10-02

### Added
- Context budgets are now denominated in estimated tokens via a
  dependency-free CJK-aware estimator (`core/token_estimate.py`), so the
  same budget means the same share of the model window whether the session
  is English/code or CJK prose (PR #172).
- Skill retrieval now combines a saturated BM25 score over the full block
  body with the existing title Jaccard score and takes the max, so skills
  whose body discusses the queried concept are no longer missed when the
  title wording differs (PR #172).
- The system prompt is now a stable cache prefix: per-turn retrieved
  content and the wall-clock timestamp no longer rebuild `messages[0]`,
  so the provider prompt cache is not invalidated from position zero on
  every call (PR #172).

### Changed
- README trimmed to essentials; stale release notes removed (PR #175).

### Fixed
- Closed audit gaps in turn-context and token-budget accounting so every
  boundary is covered (PR #172).
- Retrieval blocks now stay attached to their turns at every context
  boundary (PR #172).
- `None` token keys are treated as absent during budget migration (PR #172).
- Test isolation: `session_utils` import-time stubs are dropped from
  `sys.modules` instead of leaking into other tests (PR #174).

### Security
- Third-party security audit fixes (PR #176, 47 findings across provider,
  tool security, core, and UI/packaging): circuit breaker no longer records
  success on error-stream deltas, insecure-HTTP provider warning, `git raw`
  denies `clone`/`config`/`credential` subcommands, `-c` overrides and `::`
  transports (closes `ext::` host-RCE), Docker read-only mounts deny
  sensitive host paths in both directions, `run_code` AST-scans literal
  filesystem access against the read blacklist, ANSI-injection stripping in
  rendered output, and secret redaction in failure records and process
  listings. Five items were deliberately left for maintainer design review:
  MCP tool-result provenance, delegation budget ceiling, DNS-rebinding
  TOCTOU, airlock egress, and Docker privilege flags (see issue #177).

## [0.4.0] - 2026-09-30

### Added
- `/effort` is now the single control for reasoning effort, with six rungs —
  `off`, `low`, `medium`, `high`, `xhigh`, `max` — defaulting to `medium`.
  It is a modal selector reachable from `/model`, and
  `core/commands/_effort_flow.py` owns the flow shared by the selector and
  the aliases. The wire-v1 ratatui client intercepts a bare `/effort` the
  same way it already intercepted bare `/model` and points the user at
  `/effort <level>`. See
  [ADR 0012](docs/adr/0012-reasoning-effort-control.md).

- A third provider protocol: the OpenAI Responses API. `api_format:
  responses` targets `POST {base}/responses` and sends the Responses request
  shape — `input`, `instructions`, `max_output_tokens`, `store: false`, and
  nested `reasoning: {effort: ...}` rather than a flat `reasoning_effort`.
  Tool calls and results travel as first-class `function_call` /
  `function_call_output` items. Streaming events are normalized into the
  existing delta contract in `core/provider_responses.py`, so the Turn
  pipeline needed no changes. Select it from the TUI dropdown or run
  `/provider add <alias> <url> <KEY> responses`.
### Changed
- `/low`, `/mid`, `/deep`, `/max`, `/ultra`, and `/normal` are kept as
  aliases that print where the setting moved, so existing habits and scripts
  keep working. `apply_effort` is the one write path behind the selector and
  every alias, so they cannot drift apart.
- `MODELS[alias]["effort"]` is a per-rung map (`{rung: wire_value}`) rather
  than a flag. A model that accepts `low`/`medium`/`high` but not `xhigh`
  simply has no `xhigh` key, so the rung is never sent. An undeclared model
  gets an empty map and the parameter is omitted entirely, which is what
  keeps the default safe against an OpenAI-compatible relay that rejects it.
- A delegated worker inherits the parent's effort level, because it resolves
  from its own model alias. Its `max_tokens` stays clamped by
  `SubAgentSession.MAX_TOKENS`, so a worker chosen for speed does not inherit
  the 32k output ceiling that a high rung implies.
- Sessions saved before this release carry runtime limits but no
  `effort_level`. `infer_effort_level` reverse-infers the rung, so an old
  `/ultra` session restores as `max` instead of snapping to the default.
- The toolbar field is `Effort:` rather than `Tier:`, reading `effort_level`
  directly and falling back to reverse inference.
- The completion menu is an `HSplit` child between the output window and the
  composer instead of a `Float`. The live terminal is inline, so a float is
  only as tall as the rows below the cursor and the menu painted over the
  toolbar — the model field and the fuzzy candidates drew on top of each
  other. See
  [ADR 0010](docs/adr/0010-inline-terminal-modal.md).

### Fixed
- `/max` no longer jumps a rung. The legacy tier commands are preserved by
  pointing each at the rung that carries the tier it used to set, but `/max`
  was pointed at `max` instead of `xhigh` — so it silently applied the limits
  `/ultra` used to set, made the two commands identical, and left `xhigh`
  unreachable from any legacy alias. `/deep`, `/max`, and `/ultra` now map to
  `high`, `xhigh`, and `max` again, each keeping the iteration and token
  limits it had before the effort ladder existed.
- Changing effort no longer discards an explicit `/worker <alias>` lock.
  Every tier preset pinned the worker to `"auto"`, so `/deep` and its
  siblings silently undid the lock while the worker menu — which reads the
  on-disk policy first — kept showing the old value, so delegation ran on a
  different model than the menu claimed. `apply_effort` carries the current
  worker across.
- An idle Ctrl+C could not be exited from. Both the `c-c` binding and the
  live SIGINT handler raised into the Prompt Toolkit application task, which
  unwound past the CLI teardown, and `session.shutdown()` is the only thing
  that releases the non-daemon Turn worker. The interpreter then blocked in
  `threading._shutdown()` with SIGINT already disarmed, so the symptom was
  "cannot exit" with only SIGKILL working. Both sources now route to
  `on_idle_interrupt`, which runs the same double-press confirm the readline
  path uses, and the teardown is a `finally` so a stray `BaseException` can no
  longer strand the worker.
- The Turn status line now says `Sent` the moment Enter is pressed. The
  counter used to be stamped at `_turn_start_time`, which is only reached
  after system-prompt resets and a possible blocking summary call, so the
  toolbar read `0s` through the whole pre-request window and a slow
  time-to-first-token was indistinguishable from a dead connection.
- The toolbar no longer matches status text by substring. `_build_status`
  returned `"[model]  Idle"` and `_render_toolbar` suppressed it with
  `"Idle" not in status`, which also swallowed the recovered-draft state
  because that state's text contains "Idle" — so it had never been
  displayed. `_build_status` now returns `""` for idle.
- Model reasoning text is shown in user-friendly mode as a dim
  `🧠 [thinking]` stream rather than being hidden behind debug mode.
- `/provider effort <built-in> on` no longer invalidates the saved provider
  configuration. The opt-in persists into `custom_providers.json`, where
  every entry must carry a `base_url` and an `api_key_env`; pointing it at
  a built-in provider wrote a bare `{"reasoning_effort": true}` entry, and
  the next start rejected the entire file — every custom provider, every
  custom model, and all persisted activation state gone, with the command
  having reported success. Built-in providers are now refused with an
  explanation at the command and at the persistence boundary, and the
  opt-in only writes to a custom provider that already exists on disk.
- `/provider effort` is now offered by command completion. The handler and
  the README documented it, but the subcommand was reachable only by typing
  it exactly; a test now compares the completion list against the dispatcher
  so a new `/provider` subcommand cannot ship without one.
- A third-party relay could reject a perfectly good key with a 401 that
  PawnLogic then reported as "API key is missing or invalid; reconfigure it
  with /setkey", sending the user to rotate a working credential. The
  credential header was derived from the payload format, so a relay serving
  Anthropic-shaped payloads over `Authorization: Bearer` — which rejects
  `x-api-key` — had no configuration that could work. Authentication is now a
  separate `auth` setting (`auto`, `bearer`, `x_api_key`, `both`) defaulting to
  each protocol's historical header, selectable in the provider TUI's new
  `Auth` row, in `/provider add <alias> <url> <KEY> <format> <auth>`, and
  honoured by Fetch, Test Connection, and the real Turn alike.
- A 401 now names the credential header that was actually sent and points at
  the `Auth` setting. The old "your key is invalid" wording is kept only where
  the protocol already sends Bearer by default, so there is nothing for the
  user to change.
- A relay that does not publish `/v1/models` no longer reads as a credential
  failure: Test Connection explains that the endpoint has no model listing and
  to add models by hand.

## [0.3.13] - 2026-09-29

### Added
- A provider's `Base URL` and `Format` can now be corrected from the provider
  TUI. The detail view gained an `Edit Provider` action that reuses the
  existing Add Provider form with the current values prefilled, and saves
  through one atomic write. The provider name, its API key, its active
  state, and its loaded models are all preserved. Renaming is deliberately
  not offered: it would have to re-point every model entry and the key's
  environment variable, which cannot be done in a single write.
  `core/provider_runtime.update_custom_provider` is the new entry point.

### Fixed
- `Fetch` and `Sync` spent real money. Every candidate model was verified with
  a `POST /chat/completions` — a billable inference, not a metadata lookup.
  openrouter returns hundreds of models, so a single fetch issued hundreds of
  charged requests, took minutes at concurrency 4, and could double that on
  any model that rate-limited and was retried. Filtering now reads
  `architecture.output_modalities` from the free `/v1/models` response the
  fetch already has, so no chat request is made and the whole fetch costs one
  listing call (measured: 200 models in 0.68s, zero billable requests). The
  inference probe and its response classifier are deleted.
- `/provider test <model>` also spent real money, and worse, it spent it
  silently — the command's own output said "Connected" with no indication that
  a paid inference had just run. It POSTed `max_tokens=1` to the chat
  endpoint, which is a real billable request, not a metadata lookup. It now
  issues a single `GET` against the same free `models_url_from_base_url()`
  listing that fetch uses, which answers the two things a user actually asks
  ("is the base URL reachable", "does this key work") at no cost, and says so
  in its result: `Connected (195ms; free model listing, no inference sent)`.
  The `connection_result_from_response()` helper, which existed only to
  interpret a chat response, is deleted along with the `POST`-specific
  tolerance for a 400 that actually meant "connected, but this model is
  unusable". The honest cost: a model the key cannot use is no longer
  detected up front. It is filtered out of the list in neither case now, and
  surfaces as a normal API error on first use.
- Loading ticked models still cost a walk to the bottom of the list. The `L`
  jump fixed reach, but the common flow — tick, tick, save — still ended in
  `L` then `Enter`. The selector now takes `s` to load and stay in the list,
  and `S` to load and close, from wherever the cursor is, matching the
  existing `a`/`A` and `l`/`L` pairs. Both share one
  `_ms_load_selected()` helper with the action row, so the
  "select at least one model" guard cannot drift between the two paths. The
  panel's key hint now also says that `Enter` ticks, which it always did.
- The model list behind `Fetch` and `Sync` was effectively unusable on a real
  provider. Ticking worked, but the three actions sat at cursor index N —
  after the last model — so loading a ticked model needed one `↓` press per
  model in the list. openrouter returns hundreds of models, which made that
  200 presses with no shortcut, and the panel never printed its own key
  hints. `L` now jumps straight to the action row from anywhere, and the
  panel advertises its keys.
- Model checkboxes in the provider TUI's `Fetch` and `Sync` list could not be
  ticked after the list had been used once. The search `TextArea` is a widget
  owned by `ProviderTUI` and outlives a selection session, but
  `ProviderTUIState.begin_model_selection` only reset the mirrored
  `model_search` field. Every render re-imports the widget text over that
  reset, so the next list opened already filtered by a query from the
  previous one — and when the leftover query matched nothing, the list came
  up empty with no checkbox left to tick. The widget is now cleared alongside
  the state, so every `Fetch` and `Sync` starts from the full list.
  `ProviderTUI._begin_model_selection` is the new entry point.
- The model selector's three actions (`Load Selected`, `Load & Close`,
  `Cancel`) marked the focused one with colour only, the same defect already
  fixed for the Add Provider form and the delete dialog: with colour stripped
  or the output piped, the user could not see where `Enter` would land. They
  now mark the focused action in text as well, through a shared
  `focus_buttons()` helper used by both the dialogs and the selector.
- The provider TUI's `Delete Provider` confirmation could not be confirmed.
  Three defects combined: the dialog marked the focused button with
  background colour only, so the focus was invisible whenever the terminal
  stripped colour or the output was piped; `↑` and `↓` were unbound, so the
  keys a user reaches for first did nothing; and the cursor started on
  `Cancel`, so a bare `Enter` closed the dialog without deleting. The focused
  button is now marked in text as well as colour, and all four arrow keys
  plus `Tab` move between the buttons. The deny-by-default cursor position
  is unchanged.
- The provider detail panel's action menu and its dispatcher were two
  independent hardcoded lists, so adding a row to one without shifting every
  index in the other would have made the highlighted row run a different
  action than it showed. Both now read one `detail_actions()` list, and the
  cursor bounds are derived from it rather than hardcoded.
- Exiting the live terminal with an idle `Ctrl+C` printed a traceback on the
  way out: `Exception ignored in: <module 'threading'>` pointing into
  `live_repl.py`. An idle `Ctrl+C` raises `KeyboardInterrupt` inside the
  Prompt Toolkit Application task, `run_async` does not catch
  `BaseException`, and the unwind skips the CLI shutdown block — the only
  caller of `restore()`. The live SIGINT handler therefore outlived the REPL
  and re-raised a stray `Ctrl+C` from inside `threading._shutdown`. The
  0.3.7 `if closing: return` guard could not help: `closing` is set by
  `restore()`, which is exactly the code the exception skips. Six of seven
  recorded sessions on 2026-09-29 ended this way. `install_live_interrupt_handler`
  now publishes a `disarm` on the session and the controller calls it from
  `_observe_terminal_task`, the one seam that runs on every Application exit;
  `disarm` installs `SIG_IGN` rather than reinstating the previous handler,
  because at interpreter shutdown neither that handler nor
  `signal.default_int_handler` is safe. A normal `/exit` is unaffected —
  `restore()` still reinstates the previous handler afterwards. This removes
  the traceback only; the "stopped unexpectedly" notice and the skipped
  `session.shutdown()` remain, because an idle `Ctrl+C` is still a
  `BaseException` exit. That is recorded under Known Risks as the follow-up.

### Changed
- The provider TUI's form and dialog drawing moved to
  `core/provider_tui_form.py`. `core/provider_tui.py` was at 195/195 branch
  complexity — the exact ceiling — so the shared Add/Edit form and the
  confirmation dialogs were extracted to make room. No behaviour change.

## [0.3.12] - 2026-09-28

### Fixed
- A high-risk confirmation modal whose wait expired stayed mounted for the
  rest of the session. `prompt_for_confirmation` runs on the tool worker
  thread and marshals the modal onto the terminal's event loop, but it
  waited with a thread-side `future.result(timeout=600)`. That timeout
  does not cancel the coroutine: it stayed parked inside
  `controller.run_selector` on `await future`, so the `finally` that
  unmounts the selector never ran. `SelectorRegistry.has_state` stayed
  true, the eager selector key bindings kept capturing input, the composer
  went read-only, and everything typed was consumed as selector input —
  the reported tool-stage stall, which needed only a force-quit to clear.
  The deadline now belongs to the loop that mounted the modal
  (`asyncio.wait_for` in `run_confirmation_modal`), and the thread-side
  wait is a strictly longer backstop.
- The tool watchdog now reclaims a confirmation modal its abandoned
  worker was blocked on. A wedged tool thread is abandoned, not killed,
  so it stayed parked on `future.result()`; the modal it was waiting on
  had to be released explicitly through `cancel_pending_confirmation()`.
  The confirmation wait is also now a separate, configurable
  `confirmation_wait_sec`, clamped to stay below `tool_watchdog_sec` so
  the loop always tears the modal down while its waiter is still alive.
  Previously both deadlines were the literal `600`.
- A bare `Enter` could approve a high-risk operation while the user was
  typing something else. The live terminal routes `enter`/`c-j`/`c-m`,
  digits, arrows, `space`, `a`, and `n` to the active selector with
  `eager=True` bindings, and the confirmation modal defaulted to
  "Approve and run" — so an Enter meant as "submit my next message"
  silently approved the command. The modal now defaults to **Deny** and
  requires an explicit `y`; a bare Enter denies. It also swallows every
  key until the host has painted it at least once, so an unpainted prompt
  can never resolve a keystroke. The persistent Application now forwards
  `y` through its eager selector bindings; previously the selector unit
  test accepted `y`, but the real live UI never delivered that key. Owner
  decision, recorded in
  `docs/plans/0.3.12-confirmation-modal-lifecycle.md`.
- The status line now shows `⚠ awaiting confirmation — Esc to review`
  while a high-risk modal is mounted. It previously kept reporting the
  ordinary in-flight state, so a user could not tell a working tool from
  one blocked on a prompt they could not see.

### Added
- `tools/owner_acceptance_probe.py` turns the owner terminal acceptance
  gate into a repeatable probe. It reports the automatable half — the
  entry point starts and prints help, and the terminal guard restores
  raw mode, alternate screen, cursor visibility, mouse capture, and
  bracketed paste on exit — and lists the checks that genuinely need
  human eyes (scrollback ownership, selection/copy, glyph width, no
  duplicated output) as `manual` rather than reporting them as passing.
  Terminal restoration is determined by the final enable/disable transition,
  not by whether a mode was ever enabled. Repeatable `--manual-pass` and
  `--manual-fail` options record the owner's observations in the JSON report;
  unanswered checks remain `manual`.

## [0.3.11] - 2026-09-27

### Fixed
- Typing a prompt after a failed Turn no longer parks it silently. A failed
  Turn (rate limit, circuit open, invalid key) leaves a recovered draft that
  the live composer counted as *queued work*; a freshly typed prompt was
  therefore classified `FOLLOW_UP`, its implicit RESUME was refused by the
  anti-cascade gate, and the text was queued while the status line kept
  reporting `Idle` — the reported "typing does nothing after a 429" freeze
  that only a force-quit cleared. The recovered draft is now treated as a
  retry offer rather than a queue entry, so Enter replaces it and resumes
  explicitly. The same contract now applies to the serial (readline) path.
- `/provider fetch`, `/provider update`, and `/provider add … <fetch>` no
  longer build a second Prompt Toolkit `Application` while the persistent
  live one is running. Two `Vt100_Output` instances competing for one PTY is
  the corruption ADR 0010 forbids; the model multi-select now runs inside the
  host Application through the live-terminal controller.
- An Application task that ends without `close()` now releases the CLI loop
  instead of leaving it parked forever in `next_submission()`. A pending
  in-Application selector is resolved at the same time, and the user gets an
  explicit message rather than a silent stall that needed a force-quit.
- Answers ending in a `<`-led fragment (for example `a <3` or `1 < 2`)
  lost their tail on every event-wire consumer. The plan renderer
  holds back such fragments as a possible unfinished tag and its flush
  printed them only to stdout, which the headless server drops while a
  turn runs; the ratatui frontend then skipped the final `result`
  because it had already seen stream events, so the tail vanished
  entirely. The flush leftover is now published through the same
  content-delta seam as the streamed chunks, so `pawn serve` forwards
  it as one final `stream` event. Pinned by
  `tests/test_flush_tail_on_wire.py`.
- The ratatui frontend and the Prompt Toolkit reference client now
  append only the genuinely missing tail when a final `result` repeats
  an already-streamed answer (previously the whole answer would have
  been duplicated; against backends that hold back the tail the prefix
  guard now completes it instead of dropping it). Both clients fall
  back to rendering the `result` when no stream arrived. The ratatui
  suite also gains its first draw-level regression: a multi-line
  streamed answer must keep its line breaks on the rendered screen
  (`TestBackend`-driven, not parser-only).
- `pwn_timed_debug` executed an allowed command **twice**. Its pre-flight
  "policy check" called `HostProcessRunner.run()`, which classifies *and*
  spawns, so the command's side effects happened once inside that call and
  again on the real execution path. A CTF exploit, `nc` connection, or
  redirect therefore ran twice, and the first execution burned up to
  `time_limit_sec` before the timed loop even started. The gate now uses
  the pure `classify_host_process()` classifier and fails closed on
  anything but `ALLOW`; the command is spawned exactly once. Pinned by
  `tests/test_process_trust_routing.py::
  TestAllowPathExecutesExactlyOnce`.
- `run_code` had the same defect in a milder form: its gate also called
  `HostProcessRunner.run()`, but on the synthetic string
  `run_code(<language>)`. That string is a shell syntax error under both
  `dash` and `bash` (the `(` is glued to the literal `run_code` word and can
  never reach command position), so it never executed anything and never
  gated anything — the policy check was disconnected from the interpreter
  command that actually ran. `language` is now validated *before* any
  classification, and the gate classifies the real interpreter command
  (`<interpreter> <tmp script>`) for the Python, compiled/binary, and
  interpreted branches. Pinned by `TestRunCodePolicyGateMatchesExecution`.

  Note on scope: a command-string classifier still cannot see the danger in
  the *contents* of a script written to a temp file, so this gate is a
  consistency and defence-in-depth fix, not a sandbox boundary for
  `run_code` payloads.
- `run_code` payloads now get a content-aware policy pass that narrows the
  residual above. For the two languages whose payloads carry a tractable
  literal shell surface, embedded commands are extracted and classified
  with the same operation policy as a direct command, failing closed on
  anything but `ALLOW`: bash payloads are judged line by line (comments
  and blank lines skipped), and Python payloads are AST-scanned for
  `os.system` / `os.popen` / `subprocess` calls that spawn a shell
  (`shell=True`, or the always-shell `getoutput` /
  `getstatusoutput` family) with a literal string command. Still not a
  sandbox boundary: dynamic (non-literal) command construction,
  `from os import system` aliases, and the payload surface of
  javascript/go/compiled languages stay invisible to the classifier.
  Pinned by `TestRunCodePayloadContentGate`.
- Packaging tests no longer rebuild `build/` and `pawnlogic.egg-info/`
  in the project root on every full run. Five tests drove setuptools
  with the checkout itself as the build cwd (two `python -m build`
  invocations and three `pip install <checkout>` paths, one of them via
  `install.sh`); they now build from a throwaway copy of the worktree
  (`_worktree_build_copy`), so the real checkout stays clean and
  `git status` stays empty after a full local suite.
- Dependency audit gate established with `pip-audit` (Python: no known
  vulnerabilities) and `cargo audit` (Rust). The first Rust scan
  flagged `lru 0.12.5` unsound (RUSTSEC-2026-0002, RUSTSEC-2026-0253 —
  both fixed only in `lru >= 0.16.3/0.18.2`, unreachable under
  ratatui 0.29's `^0.12.0` pin) and the unmaintained `paste` proc-macro
  (RUSTSEC-2024-0436), all transitive through ratatui. The frontend
  crate upgraded `ratatui 0.29 -> 0.30.2` (and `crossterm 0.28 -> 0.29`),
  whose dependency tree resolves `lru 0.18.5` and drops `paste`
  entirely — zero `cargo audit` warnings remain. The wire protocol is
  untouched: golden-fixture, draw-level, and parser suites all pass,
  plus `cargo fmt --check` and `cargo clippy --all-targets -D warnings`.

---

## [0.3.10] - 2026-09-08

### Added
- `PAWNLOGIC_TUI_SERVER` environment variable lets a packaged ratatui
  frontend spawn an explicit backend command instead of resolving
  `python3` from the host PATH (release-binaries previously picked up an
  old installed pawnlogic). The override is now treated as the complete
  command instead of receiving a duplicate `-m pawnlogic serve` suffix.
  Documented in `frontends/ratatui/README.md`.

### Fixed
- **Experimental** ratatui frontend: now behaves as a usable wire client
  instead of a protocol-only shell: streamed responses are not appended
  again from the final `result`, `turn_cancelled` leaves the running
  state, backend EOF/protocol failures restore the terminal and surface
  bounded stderr, and terminal modes are restored through an RAII guard.
  The composer supports Unicode-safe cursor movement, Home/End,
  Backspace/Delete, bracketed paste, and cell-width-aware cursor
  placement; mouse capture is enabled for the documented wheel scrolling.
  `/q`, `/quit`, and `/exit` shut down locally, while modal-only wire v1
  commands fail fast with text alternatives. The Rust crate version is
  synchronized to `0.3.10`.  The ratatui frontend is an experimental
  protocol-validation client, not a full Python-REPL replacement.
- The pre-commit leak scan could be silently bypassed for sibling files
  by staging a deletion-only change to `tools/precommit.sh` in the same
  commit: the self-exclusion filter collapsed to `grep -vF ""`, which
  matches every line and emptied the scan set. The scanner's own file is
  now excluded by pathspec and every other staged file is always scanned.
  This closes that specific bypass; it does not claim the scanner is
  immune to all future bypass classes (pinned by regression tests).
- Live terminal no longer renders completed output twice. Previously a
  finished turn appeared both in the native host scrollback (via the
  `run_in_terminal` flush) and again inside the application's transcript
  viewport, which duplicated every streamed answer on wcwidth-mismatched
  terminals (CJK text + emoji under Windows Terminal / WSL). The
  application viewport now renders only text still awaiting host
  delivery (a delivery cursor gates the render cache, committed inside
  the `run_in_terminal` window so the first restored frame is already
  post-delivery), so each line is owned by exactly one surface. Live
  host flushes are also debounced to at most one per 2 s, flushed
  payloads are pre-wrapped with the host's real column count
  (`wcwidth`-measured; a row that cannot fit any glyph now emits one
  character instead of spinning, and Tab is budgeted at its 8-column
  maximum while staying byte-identical in the payload), and `close()`
  cancels the debounce reservation instead of waiting out the window,
  so shutdown is never delayed by a throughput timer. Verified by
  screen-ownership and first-frame timing regressions.

### Changed
- Session scratch directories now live under `~/.pawnlogic/sessions/`
  (`session_<id>/`) instead of cluttering `~/.pawnlogic/workspace/`.
  `workspace/` keeps only auto-named task directories and their
  `by-name/` aliases. Auto-naming promotes a session directory from
  `sessions/` into `workspace/<slug>/` and leaves a relative symlink at
  the old path so pre-swap absolute paths keep resolving; the
  `by-name/<slug>` alias is now relative across both roots.

---

## [0.3.9] - 2026-09-07

### Added
- Rust ratatui frontend (Phase 2b): source-checkout crate under
  `frontends/ratatui` speaking the v1 headless wire — fullscreen
  alternate-screen UI with a floating TOP status bar, in-app scrolling
  history, slash-command passthrough, Esc interrupt, and Enter-while-
  running steering. Release tags now also build, test, and attach
  `pawnlogic-tui-<version>-x86_64-unknown-linux-gnu.tar.gz` (with
  sha256) to the GitHub Release.
- Protocol freeze discipline (ADR 0011): the golden fixture
  `tests/fixtures/serve_events_v1.jsonl` is pinned by both the Python
  contract suite and the Rust parser; v1 fields are additive-only and
  new message types require v:2. CI gains a 🦀 Rust Frontend job
  (`cargo test --locked`) gating every PR.
- Python reference client for the headless wire (Phase 2a):
  `frontends/serve_wire.py` (wire layer + LatencyRecorder) and
  `frontends/ptk_client.py` (Prompt Toolkit shell, `--report` writes
  the latency report). Real-API latency: prompt→turn_started median
  ~4ms, interrupt→turn_cancelled ~2.4ms.
- `pawn serve` gains `prompt` + `"steer": true` — abort-and-requeue
  semantics for the synchronous serve session, dispatched immediately
  from the reader thread.

### Fixed
- The ratatui interactive loop redrew only on keypresses, hiding all
  server-driven state changes (ready, turn lifecycle, streamed text)
  until input arrived; it is now a synchronous poll loop that redraws
  every 200ms tick (futures dependency dropped).

---

## [0.3.8] - 2026-09-06

### Added
- Esc-with-queued-work is now a pure interrupt with queue handoff
  (P2-0, ADR 0009 revision): the active Turn terminates immediately and
  the oldest queued message starts as a brand-new Turn — no parked or
  recovered-draft step, no further user action, matching the Codex /
  Claude Code steer gesture. Two defects fixed on the way: the live-REPL
  Esc binding used to send a `CLAIM_STEER` control and discard the
  receipt, silently dropping the oldest queued message (and parking the
  session when it was the only queued item); and the scheduler's drive
  loop used to unwind on the interrupted turn's `KeyboardInterrupt`,
  stranding any queued work in the live path. `pawn serve` gains
  `prompt` + `"steer": true` for the same semantics over the headless
  wire.

### Added
- `pawn serve` (ADR 0011, accepted): headless NDJSON-over-stdio protocol
  server driving one session. v1 request surface is `prompt`, `command`,
  `interrupt`, and `shutdown`; events (`status`, `stream`, `tool`,
  `result`, `error`, `command_result`) carry a `{"v": 1}` version
  envelope and extend the `--eval --json` wire. `interrupt` is
  dispatched from a daemon reader thread so it reaches the scheduler
  while a turn blocks the main loop, cancelling it via the same typed
  control seam as the live REPL's Esc (the scheduler is
  cancellation-aware for synchronous sessions now, not live-mode only);
  a declined interrupt reports `interrupt_ignored`, an interrupted turn
  reports `turn_interrupted` instead of a result. Unknown request types
  are ignored; malformed lines produce a `protocol` error without
  stopping the server. While a turn runs, the session's typed Agent
  Events are forwarded live — content deltas as `stream`, tool
  lifecycle as `tool`, turn lifecycle as `status` — published via
  `SessionEventEmitter.content_delta`, which is silent for any session
  without subscribers (the REPL is unaffected). Guarded by contract
  tests in `tests/test_headless_contract.py`.

### Fixed
- Live terminal no longer clutters the permanent scrollback with transient
  turn state. The per-tool-call `Working with <name>... [n/m]` print used to
  append one scrollback line per tool call, and the status indicator was its
  own row at the TOP of the inline app block, so every host flush left a
  stale copy in the scrollback (with literal `<b>` markup). Tool progress now
  routes into `session._current_tool_activity` and renders inside the fixed
  toolbar row (`⏱ Ns · <tool> [n/m] · Esc to interrupt`, plain text); the
  separate status window is removed. The serial readline path keeps the
  historical print. Verified at the PTY byte-stream level.
- `pawn --eval` now exits non-zero when the turn fails at the API level
  (retries exhausted, circuit breaker open). Previously the process exited 0
  with an empty response, so non-interactive callers could not detect the
  failure. JSON mode emits a structured `error` event with `stage: run_turn`,
  the failure detail, and the session id for later resume.
- `pawn --eval` fails fast (exit 2, `stage: api_key`) when the selected
  model's provider key is missing, instead of burning the retry/circuit
  breaker budget on a doomed call and exiting 0 silently.

### Changed
- Startup no longer imports heavy optional stacks. The scrapling/patchright
  browser stack is probed on first use (surfaced by `/tools` status), and the
  `mcp` SDK is probed only when an MCP config actually starts servers or a
  session tears them down. Warm `--help` startup drops from ~0.70 s to
  ~0.24 s; tool surfaces and MCP behavior are unchanged. Guarded by
  `tests/test_startup_import_budget.py`.

---

## [0.3.7] - 2026-09-03

### Added
- Added `pawnlogic/terminal_transcript.py`, a single-owner transcript
  buffer that the persistent terminal, the stdout/stderr proxy, and the
  legacy output buffer all route through. The transcript owns a pluggable
  host sink so the rendered text is forwarded to the host terminal and
  captured by its native scrollback for mouse-wheel and copy/paste.
- Added `controller.run_selector` on the live terminal controller. A
  lightweight `SelectorState` or a rich `ModalSpec` is mounted inside
  the existing live `Application`; live selectors no longer accept an
  awaitable that can start a nested Prompt Toolkit application.
- Added the `pawnlogic/selectors.py` typed module with `SelectorState`,
  `SelectorRegistry`, the `PlanGuardSelector` state machine, and the
  `ModelSelector` state machine that backs `/model`.

### Changed
- Restored native terminal scrollback, mouse selection, and copy/paste
  by dropping the alternate-screen application mode. The persistent
  composer is now built with `full_screen=False` and `mouse_support=
  False`, and Prompt Toolkit's terminal-decoding and key-binding prefix
  windows are tightened so bare Escape still feels immediate while Alt
  shortcuts continue to work.
- Routed every interactive selector (`/model`, `/planguard`,
  `/provider`, `/skills`) through the single-`Application` modal
  pattern from ADR 0010. `/model` and `/planguard` install a state
  machine in the live `Application`; `/provider` and `/skills` mount
  their complete containers, focus targets, and key bindings through a
  dynamic modal root. No selector creates a second `Application` or
  exits/rebuilds the persistent one.
- The bare `/queue` command in the persistent terminal now renders
  queue status in the output viewport without pausing the interface or
  the active Turn.
- The persistent composer's `TextArea` now wraps long input at the
  terminal width and grows from one to up to five rows so long input
  is not clipped to a single fixed row.
- Added a persistent 1-line status indicator above the composer.
  The 0.3.7 inline terminal now always tells the user what the worker
  thread is doing without depending on a session-emitted `print()`:
  `[model]  Idle`, `[model]  ⏱ Ns · Esc to interrupt` while a Turn
  is in flight, `[model]  ⏸ interrupted by user` for 1.5 s after a
  user-initiated Esc / Ctrl+C interrupt, and `[model]  Idle — edit
  the draft and press Enter` for 1.5 s after a recovery prefill. A
  250 ms `loop.call_later` ticker keeps the seconds counter honest
  while the model is running. Failure is silent: a failed Turn
  parks the queue internally but does not surface a `Failed · +N
  parked` label to the user.
- **Queue toolbar simplified.** The 0.3.7 live terminal no longer surfaces
  queue counters or parked summaries in the bottom toolbar. The
  toolbar drops the `Queue: Idle · steer:N · follow-up:N` segment;
  `core/queue_tui.toolbar_queue_status` returns a single label
  (`Idle` / `Running` / `Queued` / `Recoverable` / `Failed`).
  primary live-composer help is intentionally gesture-first. The
  registered `/queue` inspection and management commands remain
  available as advanced controls and continue to render without
  pausing the active Turn.
- **Queue preview restored as a conditional surface** (owner
  real-usage feedback after the initial hidden-queue re-scope):
  the muted `↳ queued [kind] …` rows above the composer render
  only while a steer or follow-up is actually queued; an empty
  queue renders nothing, so the clean-composer goal holds. The
  rows make Enter-while-running and the Esc→CLAIM_STEER handoff
  visible instead of silently queuing input. A failed session
  collapses the rows to the one-line parked summary with the
  resume/discard hints.
- **Esc now truly steers (owner regression fix).** Interrupting a
  running Turn that has queued follow-up work hands the queue the
  baton: the worker immediately re-drives the queued entry instead
  of parking the session, and the interrupted prompt is no longer
  minted as a `queued [recovered]` preview row (the "Esc flashes an
  extra row instead of steering" report). The recovered-draft flow
  is unchanged for an empty queue: interrupting with nothing queued
  still parks the prompt as an editable recovered draft prefilled
  into the composer.
- **`/q` works while a Turn runs.** The `/exit` alias was missing
  from the running-Turn command whitelist, so `/q` typed mid-Turn
  was deferred and then queued as a prompt. `/q` now exits like
  `/exit`/`/quit`.
- **Shutdown no longer leaks `RuntimeError: Event loop is closed`.**
  Streaming-producer threads racing the terminal close hit unguarded
  `loop.call_later`/`call_soon_threadsafe` calls on the dying loop;
  the invalidation scheduler now checks `loop.is_closed()` first and
  the throttle timer is guarded.
- **Queued messages are reworkable, claude-code style.** A new
  `POP_ALL` scheduler control atomically empties the queued
  steer/follow-up lanes and the recovered slot into one joined
  draft (admission order, blank-line separated). The gestures:
  with an idle session, empty composer, and queued messages, a
  bare `Esc` — or `Up` on the empty composer, or `Alt+Up` — pops
  the whole queue into the composer for editing and resubmitting.
  While a Turn runs, `Esc` keeps its interrupt-and-steer meaning.
  Gestures and dim preview rows are the primary queue surface; the
  `/queue` commands remain available for explicit inspection and
  recovery.
- **`/abort` merged.** The previous `--all` form is removed; plain
  `/abort` now interrupts the active Turn and clears the queue in
  one call. Failure is silent on the user UI, so the only
  user-visible queue control is now a single, unambiguous verb.

### Fixed
- Fixed live host scrollback without introducing a competing VT100
  writer. Completed output lines are handed to the original stdout by
  Prompt Toolkit's `run_in_terminal` while the persistent Application
  stays alive; an unfinished partial line is emitted once during the
  final close handoff. Flushes are serialized across worker bursts,
  strip ANSI escapes, retry transient host-write failures with bounded
  backoff, and open a circuit breaker after repeated failures instead of
  spinning the event loop. The final partial-line handoff uses the same
  finite retry contract, and output publication never calls
  `Application.exit()`.
- Fixed embedded-selector replacement and shutdown races. Selector close
  and refresh callbacks are identity-guarded, so an older command's
  `finally` block cannot dismiss a newer modal; closing the persistent
  terminal also resolves the active selector future so command tasks do
  not remain suspended during CLI shutdown.
- Fixed the bare-Esc binding: pressing Escape while a Turn runs now
  interrupts the active Turn and, when the queue is non-empty, sends
  `ControlAction(kind=CLAIM_STEER)` through `session.queue_control`
  so the scheduler marks the first queued item as a steer. The model
  resumes along the new direction without the user having to type a
  follow-up. Ctrl+C keeps its existing interrupt + recovery behaviour.
- Removed the parallel `_output_chunks` buffer in `PersistentTerminal`
  so transcript ownership is unambiguous. Every output writer now
  appends to the single `TerminalTranscript`; the host sink is the
  only path that touches the original stdout.
- Fixed the owner-reported live-terminal freeze and dead keys. The
  multiline composer (`multiline=True`) combined with
  `height=Dimension(min=1, max=5, weight=0)` sent Prompt Toolkit
  3.0.52's `take_using_weights` into an infinite layout loop the
  moment a draft wrapped onto a second row, starving the key
  processor. The composer now uses `Dimension(min=1, max=5)` with
  `dont_extend_height=True`: the empty composer renders one row,
  wrapped drafts grow up to five rows, and the layout loop terminates.
- Restored Up/Down composer-history recall on wrapped drafts. The
  stock `auto_up`/`auto_down` only walk history from the first/last
  buffer row, so the multiline composer turned Up/Down into cursor
  movement inside the draft. Explicit history bindings now walk
  history regardless of cursor row; the completion menu keeps PT's
  `complete_previous`/`complete_next`.
- Reverted `mouse_support=True` (ADR 0010 §2). PT's mouse support
  enables `?1003h` any-motion tracking, which floods WSL / Windows
  Terminal with motion packets and swallows the host's native wheel
  scrollback. Wheel scrolling now scrolls the host terminal's own
  scrollback; multiplexer-emitted `Keys.ScrollUp`/`Keys.ScrollDown`
  packets still reach the output viewport bindings.
- Removed `bypass_print`: auto-correct notices now render through the
  terminal sink (in-Application transcript) instead of raw host-PTY
  writes that interleaved with PT's VT100 cursor positioning (the
  `Select modelel for this session` scramble).
- Replaced the pause/teardown/resume workaround for `/provider` and
  `/skills` with embedded modal containers. Their standalone
  Applications remain available only to the serial/readline path; the
  live path keeps one Application, one key processor, and one PTY
  renderer for the whole selector round trip.
- Bounded the live render cost for large sessions. The output window
  renders the trailing `1000` transcript lines (not the full buffer),
  caches the render against the transcript's monotonic version, and
  throttles cross-thread invalidation to 30 fps with a trailing-edge
  repaint. Measured at the owner's 6,000-line session: renders no
  longer re-parse 250KB per frame and keys stay responsive while a
  stream runs.
- High-risk tool confirmations render as an in-Application yes/no
  selector while the live terminal is up, marshalled onto the
  terminal's event loop from the tool thread. The synchronous
  `input()` fallback remains for non-live terminals; the previous
  behavior raced the composer for stdin and leaked the
  `Type 'yes' ...` prompt into the recovered draft.
- Guarded the live SIGINT handler during shutdown so a stray Ctrl+C
  at exit no longer raises from inside `threading._shutdown` (the
  traceback printed on the owner's exit path).
- Parked the queue after a failed Turn (cascade fix). An automatic
  RESUME — the drain a new FOLLOW_UP submission triggers — is now
  rejected while the session is failed or aborted: with a dead
  provider (rate limit, circuit open, invalid key) every queued
  prompt re-ran into the identical failure and piled error lines
  onto the page. The control surface keeps an `explicit` flag:
  `/queue resume`, and Enter on the recovered draft, always proceed.
  Mirrors the queue-until-idle-and-healthy contract of claude-code's
  QueryGuard. 0.3.7 hides the parked state from the user UI (the
  toolbar's `Queue:` segment and the per-row preview are gone); the
  internal anti-cascade gate is preserved but failure is silent on
  the user surface.
- Made the bottom toolbar width-adaptive. The single toolbar row was
  clipped mid-field on 80-column terminals (`... follow-u`); fields
  now render most-important-first within a ~100-column budget and
  the long directory path only appears when the shorter fields leave
  room.

### Tests
- Added `tests/test_live_terminal_inline.py` covering the inline
  terminal contract: native keyboard events stay in the host terminal
  while a modal is open, the persistent composer's `wrap_lines` is
  True, and stdout restoration round trips cleanly.
- Added `tests/test_model_selector_modal.py` coverage that executes
  the real `/model`, `/planguard`, `/provider`, and `/skills` command
  paths and rejects a second Application or host-Application exit.
  Added live host-flush coverage for complete lines, partial lines,
  CR/BS rewrites, worker bursts, close de-duplication, and transient
  write failures. Manual PTY mouse-selection/copy acceptance remains a
  pre-release gate.
- Added `tests/test_status_line.py` pinning the persistent status
  line contract: the running indicator shows the elapsed seconds
  while a Turn is in flight, the post-interrupt banner holds for
  1.5 s and returns to `Idle`, and the line never surfaces queue
  counters or `+N parked` labels.
- Added `tests/test_enter_during_turn.py` pinning the auto-enqueue
  contract: Enter during a running Turn sets `SubmissionKind.STEER`
  and reaches `session.submit_live_turn` without blocking the event
  loop, so the status ticker keeps redrawing and a follow-up
  keypress echoes into the composer unchanged.
- Added live-terminal regressions: tail-bounded rendering with
  version caching, Up/Down history recall on wrapped drafts,
  auto-correct notices staying in the transcript, and no bypass
  seam for raw host-stdout writes. The PTY e2e planguard flow now
  asserts on the selector rendering instead of host-PTY notice
  bytes.

### Release
- Published 2026-09-05 via Trusted Publishing from
  `Publish to PyPI` workflow run
  [`33974631898`](https://github.com/john0123412/PawnLogic/actions/runs/33974631898).
  Full test gate + Dynamic E2E + distribution build + PyPI
  fresh-install smoke + GitHub Release creation all green.
  PyPI: <https://pypi.org/project/pawnlogic/0.3.7/>;
  GitHub Release:
  <https://github.com/john0123412/PawnLogic/releases/tag/v0.3.7>.
  The first two attempts at the tag-driven publish workflow hit a
  transient Dynamic E2E flake on
  `test_live_bare_escape_interrupts_one_turn_without_another_keypress`
  (CI-runner `pexpect` timed out waiting for the post-Esc
  "Status: interrupted" banner); the rerun cleared it and the
  underlying PTY esc behavior is intact. See `AGENT.md` "Known
  Risks" for the retained environment-sensitive note. PR #124
  (inline terminal repair, `7a40374`),
  PR #125 (post-merge owner-acceptance record, `58ae1e8`),
  PR #126 (release-prep README + `.release-ready`, `530d8df`)
  all merged into `main` before the tag was force-updated to
  `530d8df` (the tag ruleset blocks deletion).

## [0.3.6] - 2026-09-02

### Added
- Added an `/ultra` runtime tier that keeps the MAX token, context, output,
  and time limits while raising the tool-call iteration limit from 100 to 150.
- Added the queue TUI and command controls for stable-ID recall, removal, and
  steer/follow-up type conversion, with a text fallback for non-interactive
  sessions.
- Added the live-composer Alt+Up recall shortcut and a queue-state toolbar.
- Added live-composer Enter steering and Alt+Enter follow-up queueing while a
  Turn runs; the readline fallback remains serial.
- Added a persistent Prompt Toolkit terminal layout that keeps streamed output
  above a fixed bottom composer and toolbar, including safe temporary handoff
  to interactive slash-command selectors.
- Added restart recovery entry points `pawn --continue` and
  `pawn resume <session>`; both load an editable draft without auto-running it.

### Changed

- Changed `/abort` to interrupt only the active Turn; `/abort --all` also
  clears queued and recovered work, while `/queue clear` clears queues without
  interrupting active work.
- Routed live-mode stdout, stderr, and command sink output through the
  persistent terminal buffer so rapid streams cannot overwrite drafts or
  splice accepted steering text into the active response.

### Fixed

- Fixed consecutive Enter submissions after text-only responses: queued input
  is now shown as muted rows above the composer, unclaimed steer messages drain
  as independent subsequent Turns, stale keypress lanes are reconciled at
  dispatch, and scheduler admission errors no longer surface as generic
  internal failures.
- Changed bare `/queue` in the persistent terminal to render queue status in
  the output viewport without pausing the interface or active Turn.
- Fixed delayed bare-Esc interruption by shortening Prompt Toolkit's terminal
  decoding and key-binding prefix windows while preserving Alt shortcuts.
- Fixed live Esc/Ctrl+C recovery so cancellation waits off the UI thread and
  automatically prefills one editable recovered draft; submitting an edit
  replaces the interrupted prompt exactly once instead of silently stopping
  or replaying the original prompt first.
- Fixed mouse-wheel routing in the persistent terminal: coordinate-aware and
  multiplexer fallback events now scroll output history without recalling
  composer history, and reaching the tail restores automatic output following.
- Fixed a streamed-output render race that could point Prompt Toolkit's cursor
  past its cached fragment lines, open an internal "Press ENTER to continue"
  screen, and consume the user's next submitted prompt.
- Kept valid provider models selectable when chat probes hit rate limits or
  transient transport failures; models are hidden only after a definitive
  model-identity rejection.
- Kept slash-command completion objects usable when Prompt Toolkit is
  explicitly disabled, so serial-fallback validation no longer fails on the
  completer's return-value contract.

## [0.3.5] - 2026-08-30

### Added
- Added an interactive `/planguard` selector for choosing advisory or strict
  plan-guard mode.
- Added fuzzy slash-command auto-correction for unique registered-command
  prefixes and subsequences, while ambiguous input only lists candidates.

### Changed
- Changed the DEEP and MAX tier plan-guard defaults from strict to advisory;
  strict mode now requires explicit selection.

### Fixed
- Prevented ambiguous fuzzy slash commands from executing an arbitrary first
  match; ambiguous input now lists candidates and runs nothing.
- Let slash-prefixed edits replace an interrupted queued Turn and remain
  retryable across repeated interruptions, while preserving `/queue` and
  `/abort` as recovery controls.
- Denied `localhost` and every reserved `.localhost` subdomain before DNS
  resolution so resolver failures cannot bypass loopback protection.

### Tests
- Added direct-dispatch and terminal E2E coverage for ambiguous commands,
  repeated plain/slash-prefixed retry edits, clearing or aborting preserved
  work, and DNS-independent localhost namespace blocking.

## [0.3.4] - 2026-08-29

### Added
- Added persisted FIFO message-queue state, including queued and pending
  messages, plus `/queue` and `/abort` controls for inspecting or clearing it.

### Fixed
- Recovered native tool execution when a plan-only response precedes the next
  eligible tool batch, while keeping the recovery bounded to avoid loops.
- Correctly merge provider tool-name deltas delivered as repeated complete
  names, incremental fragments, or cumulative snapshots.

### Tests
- Added regression coverage for message-queue persistence and recovery,
  plan-only native tool flows, and provider tool-name delta protocols.

## [0.3.3] - 2026-08-28

### Fixed
- Standardized model-facing text tool calls on wrapped JSON and repaired
  malformed plan-following XML or JSON calls before session extraction.
- Kept parser-recovery diagnostics in debug mode while preserving concise
  user-facing failures for malformed calls that cannot be recovered.
- Restored fuzzy completion match metadata and isolated CLI transcripts from
  provider keys and runtime provider configuration.

### Tests
- Added regression coverage for multiple wrapped calls, quote-aware JSON
  repair, plan-following malformed calls, native provider tool calls, fuzzy
  completion entry points, and deterministic CLI transcripts.

## [0.3.2] - 2026-08-12

### Added
- Added a bounded two-worker Delegation Runtime path for supported batch
  callers. FIFO admission and input-order results are retained, while
  `delegate_task` remains a single-task compatibility adapter.
- Added per-task RuntimeContext forks, unique `.tasks/` workspaces, bounded
  output collection, task-local cancellation, and thread-safe delegation-event
  forwarding for concurrent children.
- Added unified skill pack management TUI (`/skills`): arrow-key navigation,
  Space/Enter to toggle, Tab to switch between list and button row, search,
  and bulk operations (All/Clear/Invert/Sync/Rescan). State persists in
  `~/.pawnlogic/skills_enabled.json`. New packs default to disabled; users
  enable what they need. Fits standard 24-line terminals.
- Added 41 third-party skill packs from `zhaoxuya520/reverse-skill` (MIT)
  covering reverse engineering, penetration testing, malware analysis,
  digital forensics, and more. All new packs excluded from PyPI wheels and
  release archives via `.gitattributes export-ignore`.

### Security
- Concurrent execution now requires a forkable parent RuntimeContext and
  permits only task-isolated file Tools. Shell, network, container, extension,
  MCP, browser, pwn, sandbox, and other non-isolated Tools fail closed before
  their handlers run.

### Refactored
- Removed `/sp` and `/skillpack` commands; all skill pack management is now
  unified under `/skills` (TUI, install, sync, rescan).
- Archived completed release plans under `docs/plans/archive/`.
- Merged `GUIDE.md` content into `README.md` and project memory into `AGENT.md`
  to reduce documentation surface area.

### Tests
- Added concurrent context/workspace round-trip, budget, cancellation,
  deadline, output-isolation, and non-isolated-Tool denial regression coverage.

## [0.3.1] - 2026-08-12

### Fixed
- Tolerate bounded transient empty `readline()` results in chunked SSE streams
  without converting persistent empty reads into an unbounded polling loop.
- Bound `find_files` traversal with a default 10-second monotonic deadline and
  identify timed-out results as partial.
- Require a valid Engagement Scope before allowing an active probe against an
  authorized private target.
- Resolve host-executed handlers from complete, owned ToolSpecs and run public
  delegated tasks through the serial orchestrator with cooperative
  cancellation and shared budgets.

## [0.3.0] - 2026-07-27

### Added
- Added explicit Extension discovery and lifecycle control through
  `pawnlogic.extensions`, with disabled-by-default metadata discovery,
  transactional contribution ownership, rollback, and startup isolation.
- Added host-owned delegated-model policy, structured context, provenance-aware
  knowledge retrieval, versioned Agent Events, and deterministic serial
  multi-Agent orchestration with task lineage, deadlines, cooperative
  cancellation, and atomic token/Tool/cost budget claims.
- Added dynamic completion for delegated-agent allow/deny policy commands and
  documented the additive NDJSON Agent Event envelope.

### Security
- Added shared HTTP(S) Network Policy enforcement for credential-bearing,
  metadata, special-address, private-target, DNS, and redirect decisions.
- Kept proposed security Extensions independently packaged, published, and
  explicitly enabled; the core distribution contains no security package,
  security console script, or security dependency.
- Kept multi-Agent execution serial until Workspace and RuntimeContext
  isolation tests can prove concurrency above one safe.

### Tests
- Added installed-layout Extension compatibility, bounded delegation,
  structured context, knowledge fallback, Agent Event redaction, serial
  orchestration, and distribution-content regression coverage.

### Changed
- Release publishing now gates on the source commit and on a post-upload
  install. A production tag must point at a commit contained in `main`, the
  exact built artifacts are pinned by hash, and the published distribution is
  reinstalled from the index into a fresh environment to confirm the served
  wheel, the reported version, and a working `pawn` console script before the
  GitHub Release is created.
- Continuous integration now covers stacked release-work branches through pull
  requests, and `main` requires a pull request with passing lint, documentation,
  type, and fast-test checks.

## [0.2.3] - 2026-07-14

### Added
- Added canonical path containment through `core/path_policy.py` with
  `resolve_within()` and `safe_filename_fragment()` to prevent workspace
  traversal, symlink escapes, and hostile MCP server-name injection.
- Added centralized host-process trust enforcement through `core/host_process.py`
  with `HostProcessRunner`, `HostProcessRequest`, and `ProcessOutcome` dataclasses
  so host code execution and debugger subprocesses share one Operation Decision
  and environment-scrubbing module.
- Added transactional provider mutations through `core/provider_transport.py` with
  `ProviderDefinition`, format-specific headers, and validated definitions before
  any disk or registry write; on write failure, disk and memory stay unchanged.
- Added unified retry and circuit-breaker policy through `core/api_retry.py` with
  `RetryPolicy` dataclass loaded at request start, shared HTTP/transport
  classification, half-open probe lease, and configurable
  `PAWNLOGIC_API_RETRY_MAX` / `PAWNLOGIC_API_RETRY_AFTER_MAX` environment
  controls.
- Added authoritative runtime evaluation core with child-process deadlines,
  atomic artifact replacement, schema-versioned JSONL records, and redacted
  summaries in `tools/eval/`.
- Added offline replay scenarios with provider stream fixtures covering text,
  usage, tool-call, retry, malformed-event, and partial-stream interruption
  without network access.
- Added bounded codex goal runner (`tools/codex_goal_run.sh`) with one-run
  locking, manifest, heartbeat, checkpoint, wall-clock timeout, and explicit
  capability gates for maintainer-only unattended work.
- Added explicit `ToolExecutionOutcome` and `TurnToolLoop` in
  `core/session_tool_loop.py` for deterministic tool-batch ordering, guard
  decisions, Plan correction timing, and internal tool outcomes.
- Added `SessionSnapshot` and `MessageHistory` in `core/session_snapshot.py` and
  `core/message_history.py` as the single persistence interface for manual save,
  autosave, and dangling-message repair.
- Added `contextvars` activation scopes to the existing `RuntimeContext`, making
  it the authoritative per-session runtime-state owner; legacy globals remain
  synchronized compatibility mirrors only.
- Added `ToolSpec` with handler, schema, phases, trust, and capabilities metadata
  in the Tool Registry so built-in and MCP tools share one Registry seam.
- Added per-file line and complexity architecture budgets in
  `tools/check_architecture_budget.py` with CI regression ceilings.
- Added code-index freshness validation, module map, plan index, and
  progressive-disclosure agent docs for issue tracking, triage labels, and domain
  context.

### Changed
- Browser screenshot and MCP binary asset paths now use canonical path resolution
  and safe filename sanitization instead of string-prefix checks.
- Host shell, code-execution, and pwn debugger subprocesses now share Operation
  Policy decisions; Docker network/destructive actions and delegate capabilities
  remain explicitly gated, while browser access keeps its dedicated network
  trust warning.
- Docker cleanup is restricted to PawnLogic-labelled containers and resources;
  unscoped global prune is no longer called.
- Provider fetch now uses format-specific headers (OpenAI bearer, Anthropic
  x-api-key) instead of reusing OpenAI headers for all formats.
- Provider mutation now validates name, URL, format, and definition metadata
  before writing API keys; invalid providers are rejected early.
- Provider runtime failures for malformed JSON and model entries now return
  stable user-facing errors instead of propagating parser or type failures.
- Retry policy is now loaded at request start with bounded validation instead of
  being captured at module import time.
- DNS, refused, reset, timeout, and retryable HTTP failures are retried only when
  no partial response has been emitted; malformed URLs, certificate errors, auth
  errors, unsupported models, and payload errors are not retried.
- Circuit-breaker half-open state now has a single probe lease; success is marked
  only after response consumption completes.
- Runtime evaluation now enforces real deadlines through child-process termination
  instead of post-return classification; `subprocess.TimeoutExpired` is classified
  as `timed_out` consistently.
- Runtime evaluation artifacts now include schema version, unique run ID,
  monotonic timing, and atomic file replacement; fields are allowlisted and raw
  provider output is never stored.
- CLI startup and REPL ownership split into `pawnlogic/startup.py` and
  `pawnlogic/repl.py` while keeping `pawnlogic/cli.py` as the public facade.
- Provider TUI state transitions moved into typed, deterministic
  `ProviderTUIState` methods with no disk or network side effects; all mutations
  route through `ProviderRuntime`.
- Tool implementations split by ownership: `tools/text_patch.py` for
  SEARCH/REPLACE, `tools/shell_ops.py` for host shell orchestration,
  `tools/docker_plan.py` for Docker plan validation,
  `tools/pwn_binary.py` for pure binary helpers, and `tools/pwn_debugger.py` for
  GDB script planning.
- `RuntimeMetrics` is now the sole counter owner for completed, interrupted,
  failed, autosaved, usage, retry, tool, and failure-class counters.
- `/stats`, Turn summaries, and eval read immutable metrics snapshots.

### Fixed
- Fixed browser screenshot paths that could escape the workspace through
  absolute or traversal filenames.
- Fixed MCP binary asset filenames that could contain path separators from
  unsanitized server names.
- Fixed host process and Docker operations that bypassed the shared Operation
  Policy or lacked explicit network/destructive authorization.
- Fixed Anthropic-format model fetch that used OpenAI bearer headers instead of
  `x-api-key`.
- Fixed provider mutation that could persist keys before metadata validation,
  leaving invalid entries on disk.
- Fixed streaming and non-streaming retry classification that differed; retry
  and timeouts are now captured at request start with bounded validation.
- Fixed runtime eval that classified timeouts after a scenario returned instead
  of enforcing a real deadline through child-process termination.
- Fixed runtime eval artifact filenames that could collide when created in the
  same second.

### Tests
- Added path containment tests for traversal, symlink, sibling-prefix, and
  hostile server-name scenarios.
- Added host-process trust enforcement tests for spawn-before-policy regression,
  Docker network authorization, and label-restricted cleanup.
- Added provider transaction tests for Anthropic fetch headers, invalid response
  shapes, invalid URL save ordering, malformed custom-provider recovery, and TUI
  write rollback.
- Added retry policy tests for DNS/refused/reset/timeout classification,
  partial-stream no-retry, half-open probe lease, and configurable environment
  controls.
- Added runtime evaluation tests for negative/zero budgets, hard timeouts,
  duplicate filenames, interrupted writes, unknown statuses, and redaction
  variants.
- Added tool registry tests for atomic handler/schema/phase/trust/capabilities
  registration and delegate capability filtering.
- Added turn tool loop tests for message ordering, Plan corrections, phase
  switches, concurrency truncation, interrupts, audits, metrics, and autosave
  timing.
- Added session persistence tests for manual save, autosave, load, dangling
  message repair, pinned messages, and `reasoning_content` handling.
- Added runtime context tests for two isolated contexts with independent mode,
  config, cwd, workspace, and output sink.
- Full local non-E2E test suite: 878 passed.

## [0.2.2] - 2026-07-07

### Added
- Added a local runtime evaluation harness with redacted JSONL artifacts for
  deterministic offline checks, safe tool smoke, bounded real API smoke,
  optional Docker/browser/CTF suites, and CI-safe offline runtime evaluation.
- Added deterministic CLI transcript checks for core slash-command flows.
- Added configurable provider retry controls through
  `PAWNLOGIC_API_RETRY_MAX` and `PAWNLOGIC_API_RETRY_AFTER_MAX` while
  preserving existing defaults.

### Changed
- Split API payload and header construction into `core/api_payloads.py` while
  preserving `core/api_client.py` compatibility helpers, public stream delta
  dicts, provider visibility, message shape, and `reasoning_content`
  persistence.
- Updated CI to run the offline runtime evaluation suite in the fast Python
  3.11 path and upload redacted runtime evaluation artifacts.

### Tests
- Added coverage for runtime evaluation artifact schema, redaction, spend
  guards, temporary runtime-home handling, CLI transcripts, safe local tool
  smoke, optional dynamic debug suites, and API payload helper compatibility.
- Remote-validated the 0.2.2 PR sequence through GitHub Actions before release
  preparation.

## [0.2.1] - 2026-07-06

### Changed
- Prepared the 0.2.1 stabilization release with the typed-island CI command
  aligned to the local release-validation mypy scope.
- Updated release-facing documentation and security support metadata for the
  0.2.1 public release.

### Tests
- Expanded install smoke, CLI user-friendly mode, provider visibility, provider
  stream adapter, tool trust-boundary, workspace cleanup, runtime metrics, and
  release documentation guard regressions.
- Verified dynamic package version metadata, installed entry point discovery,
  stream delta dict shape, tool result message shape, runtime metrics
  isolation, documentation structure, release consistency, and wheel
  skill-pack exclusion checks for the 0.2.1 release path.

## [0.2.0] - 2026-07-02

### Added
- Added an internal runtime metrics snapshot for turn count, provider retry
  count, token usage, tool count, tool latency, and failure-class counters
  without telemetry, persistence schema changes, or default terminal output
  changes.
- Added generated skill-pack manifest metadata that marks third-party CTF skill
  pack redistribution as blocked until review metadata is complete.

### Changed
- Continued 0.2.0 consolidation by isolating provider stream readers, expanding
  the internal turn-state snapshot, and centralizing trust-boundary notice
  categories while preserving public CLI, provider visibility, stream delta
  dicts, tool result message shape, and reasoning persistence behavior.
- Expanded the typed-island mypy check to cover the new runtime metrics module,
  provider stream module, MCP client manager, browser operations, and LSP-lite
  helper.

### Tests
- Added coverage for unified API retry policy, MCP failure paths, browser tool
  recovery paths, trust-boundary categories, internal runtime metrics snapshots,
  and skill-pack metadata packaging boundaries.
- Strengthened wheel packaging checks to assert that PyPI wheels contain zero
  top-level `skills/` files.

## [0.1.7] - 2026-07-02

### Added
- Added release consistency preflight checks so `config/paths.py`,
  `README.md`, `README_zh-CN.md`, `CHANGELOG.md`, and `SECURITY.md` must agree
  on the current public release before CI proceeds.
- Added regression guards for formal zh-CN documentation filenames so legacy
  `*_CN.md` names do not re-enter the tracked documentation set.

### Changed
- Continued low-risk `AgentSession.run_turn()` decomposition by extracting
  autosave checkpoint and anti-loop injection bookkeeping helpers while
  preserving message shape, tool-call serialization, reasoning persistence, and
  tool result ordering.
- Expanded the typed-island mypy check to cover workspace cleanup and
  maintenance tools used by documentation, release, and CTF skill-pack flows.

### Fixed
- Restored the existing workspace if backup restore replacement fails after
  moving the current workspace aside, and kept failed restore staging
  directories cleaned up.
- Consolidated provider stream interruption handling behind a shared helper
  while preserving partial-content stream end events and no-partial error
  behavior.

### Tests
- Added focused coverage for zh-CN documentation naming, release consistency,
  turn tool-result ordering, provider stream interruption invariants, Anthropic
  multi-tool stream ordering, workspace restore rollback paths, and the expanded
  typed island.

## [0.1.6] - 2026-07-01

### Security
- Made workspace backup restore atomic by extracting archives into a staging
  directory first, requiring a restored `workspace/` directory, and replacing
  the current Workspace only after extraction succeeds.

### Changed
- Continued decomposing `AgentSession.run_turn()` by extracting plan-guard,
  concurrency-limit, and tool-batch execution helpers while preserving the
  existing Turn message shapes and Tool Call result ordering.
- Consolidated provider stream reader selection behind an internal
  `_read_sse_lines()` helper without changing the public stream delta schema.
- Expanded the CI mypy typed island to cover API error formatting, hybrid Tool
  Call parsing, tool registry snapshots, and context-window helpers.

### Fixed
- Preserved the current Workspace when restore extraction fails or when a backup
  archive lacks the required `workspace/` directory.
- Fixed the hybrid Tool Call parser's local regex match typing so the expanded
  typed-island check passes without broadening mypy scope.

### Tests
- Added stream-reader regression coverage for Anthropic `tool_use` deltas,
  OpenAI usage chunks, Retry-After handling, and pre-content stream resets.
- Added maintenance-tool coverage for `tools/merge_ctf_skills.py`, including
  dry-run behavior, default non-overwrite behavior, forced overwrite behavior,
  and invalid source directory errors.
- Verified the 0.1.6 release branch with Ruff, typed-island mypy, translated
  documentation structure checks, Python 3.10/3.11/3.12 non-E2E suites, dynamic
  E2E, package build checks, and wheel skill-pack exclusion checks.

## [0.1.5] - 2026-06-28

### Security
- Hardened workspace backup restore so tar archives are validated before the
  current workspace is moved. Restore now rejects absolute paths, parent
  traversal, links, and special-file entries that could write outside the
  runtime home or create unsafe filesystem objects.

### Added
- Added focused coverage for workspace cleanup restore safety, LSP-lite code
  navigation helpers, and translated documentation structure checks.
- Added a narrow mypy typed-island CI check for extracted turn, tool, runtime,
  and provider-runtime modules.

### Changed
- Split safe turn preparation, empty-response recovery, and assistant/tool-call
  message appending out of `AgentSession.run_turn` while preserving the existing
  message shape and tool execution behavior.
- Extracted OpenAI payload/header builders and OpenAI/Anthropic SSE line
  readers from `stream_request` while keeping the existing dict delta protocol.
- CI now runs the typed-island check after Ruff and before both fast and release
  test jobs.

### Fixed
- Fixed workspace restore when no current workspace exists; the restore result
  no longer references an unset replacement path.

### Tests
- Verified targeted workspace cleanup, LSP-lite, documentation structure,
  typed-island mypy, provider runtime, tool executor, session, turn, and API
  stream helper tests locally during release preparation.
- Verified the remote release branch with Ruff, typed-island mypy, Python
  3.10/3.11/3.12 full non-E2E matrix, dynamic E2E, and Docs workflows before
  merging to `main`.

## [0.1.4] - 2026-06-19

### Added
- Added an operation policy for host shell execution with structured
  allow/confirm/deny decisions, risk levels, redacted commands, matched rules,
  and JSONL audit records.

### Changed
- `run_shell` now evaluates operation policy before subprocess startup. Low-risk
  commands run normally, medium-risk commands are audited as misuse risk,
  high-risk commands require interactive confirmation, and critical operations
  are denied by default.
- Non-interactive execution, including `pawn --eval`, fails closed when a
  high-risk host shell command would require confirmation.
- Repositioned `DANGEROUS_PATTERNS` as a compatibility risk classifier instead
  of a direct host-shell security boundary.

### Tests
- Added targeted tests for operation-policy classification, path-boundary
  checks, audit redaction, high-risk confirmation behavior, non-interactive
  fail-closed behavior, and critical denial before `subprocess.Popen`.

## [0.1.3] - 2026-06-19

### Fixed
- Hardened git clone transports for skill-pack installation and `git_op clone`
  by allowing only `https://`, `ssh://`, and `git@host:owner/repo.git`
  remotes while explicitly disabling `ext`, `fd`, and local `file` transports.
- Fixed the Docs workflow path filter so changes to `GUIDE.md` trigger
  translated document structure checks.
- Restricted Docker host mounts so read-only mounts are workspace-bound by
  default and credential paths or Docker sockets remain blocked.
- Prevented `check_service` from returning `PAWN_*` or `API_*` environment
  variables in tool output.
- Stopped duplicating provider keys into shell startup files; provider setup now
  persists keys only through PawnLogic's private `.env` path and current
  process environment.
- Made provider auto-routing respect inactive providers for fast-peer,
  configured-model, and automatic vision-model selection.
- Private runtime directories, SQLite database files, and log files now use
  restrictive local permissions where supported.
- Replaced misleading generic "System is busy" messages for internal parser
  and traceback failures with debug/log guidance.
- Fixed write blacklist path checks to use path boundaries instead of string
  prefixes.

### Tests
- Verified the 0.1.3 release branch locally with ruff, translated document
  structure checks, fast PR tests, full non-E2E release tests, dynamic E2E,
  wheel/sdist build, twine metadata validation, dependency checks, and package
  content checks.

## [0.1.2] - 2026-06-18

### Added
- Added `/ctf` workspace commands for CTF challenge metadata:
  `init`, `status`, `artifact`, `remote`, `flag`, `solved`, and `writeup`.
- Added `core/ctf_workspace.py` for local `ctf.json` metadata, optional CTF
  audit metadata, and deterministic Markdown writeup draft export.
- Added `THIRD_PARTY_NOTICES.md` with license-gated redistribution decisions
  for tracked CTF skill-pack candidates.

### Changed
- Clarified that `pawnlogic[ctf]` installs CTF tooling dependencies only.
  Third-party CTF skill packs remain source-checkout or user-installed
  extension assets unless their upstream redistribution license and notices
  are reviewed.
- Archived the completed `0.1.1` release plan and added a `0.1.2` CTF workflow
  polish plan focused on attribution, optional skill-pack installation, solve
  trace metadata, and writeup export.
- Extended the existing JSONL tool audit format with an optional `metadata`
  object. When a workspace has `ctf.json`, audit records include a `ctf`
  sub-object with challenge context.
- Documented CTF skill packs as optional user-installed extension assets in
  README, GUIDE, skills documentation, and agent instructions.
- Excluded unclear-license CTF skill-pack directories from generated release
  source archives with `.gitattributes export-ignore`, while keeping them as
  source-checkout development assets until license review is complete.
- Replaced concrete public CTF SSH credential examples in tracked skill content
  with placeholders.
- Split CI into fast Python 3.11 PR feedback and release/manual validation.
  Release validation keeps the Python 3.10/3.11/3.12 matrix, packaging tests,
  and dynamic E2E coverage without running E2E twice on the same path.

### Tests
- Added tests for CTF metadata persistence, atomic `ctf.json` writes, `/ctf`
  command behavior, audit metadata compatibility, writeup export, explicit
  solved confirmation, Markdown table escaping, third-party notice coverage,
  changelog structure, and wheel/sdist skill-pack exclusion.
- Marked real CLI/process E2E tests as `e2e` and package build/install/archive
  tests as `slow` and/or `packaging` so normal PR CI excludes only expensive
  integration paths.
- Final local 0.1.2 verification reached 565 passed tests before publishing:
  557 non-E2E tests plus 8 dynamic E2E tests.

## [0.1.1] - 2026-06-15

### Changed
- Rebuilt release documentation and package metadata so the next PyPI long
  description, documentation URL, changelog, README, and supported versions are
  aligned before publishing.
- Provider and model runtime state now uses a re-entrant store lock around
  mutation helpers and snapshot reads, while preserving the legacy
  `PROVIDERS` and `MODELS` compatibility dictionaries.
- Provider commands now read provider/model tables through detached snapshots,
  and the provider TUI uses local stable snapshots for repeated model/provider
  rendering paths.

### Fixed
- Updated the generated runtime environment template to use the current default
  model alias, `ds-v4-flash`, instead of the obsolete `ds-chat` example.
- Updated the security support table so the current public release line is
  visible before publishing.
- Replaced direct runtime config writes with same-directory temporary writes,
  flush/fsync, and `os.replace()` for `custom_providers.json`, sync metadata,
  provider TUI model deletion, and `.env` key persistence.
- Preserved private `0o600` permissions for persisted `.env` keys.
- Quoted first-run shell `export` lines with shell-safe quoting while keeping
  the exact key value in the current process environment.
- Made startup session resume failures, malformed provider JSON, provider TUI
  model deletion failures, and unexpected provider completer refresh failures
  visible through warnings or concise user-facing status messages.

### Tests
- Added coverage for atomic runtime writes, `.env` permissions, shell export
  quoting, malformed provider JSON handling, startup resume failure handling,
  provider TUI model deletion errors, completer refresh warnings, and provider
  store lock re-entrancy.

## [0.1.0] - 2026-06-15

### Added
- Added `core/tool_result.py` with stateless tool-result helpers and a
  per-turn `ToolResultProcessor` for truncation, audit logging, directory
  search hints, repeat-error detection, and anti-loop injections.
- Added `core/turn_guards.py` to concentrate urgent-mode handling,
  empty-response retries, chain-of-thought guard decisions, and concurrent
  truncation cleanup outside the main turn loop.
- Added `core/tool_registry.py` as the canonical ToolRegistry module, with
  snapshot APIs and compatibility refresh paths for legacy `TOOL_MAP` and
  `TOOLS_SCHEMA` callers.
- Added centralized trust-boundary notice helpers in `core/trust.py` so shell,
  browser, fetch, Docker, delegate, and insecure-provider warnings share the
  same permission taxonomy and wording.
- Added static release-workflow guardrails that prevent reintroducing
  long-lived PyPI tokens or `twine upload` publishing paths.

### Changed
- Reduced `AgentSession.run_turn` by moving tool-result processing and guard
  decisions behind dedicated modules while preserving public session behavior.
- Delegate sub-agents now share the main ToolExecutor path and registry
  snapshots, reducing drift between parent and delegated tool execution.
- Dynamic runtime configuration reads and writes now flow through a unified
  runtime interface, reducing split state between command handlers, sessions,
  and configuration globals.
- Provider and model mutation paths now go through a store interface with
  detached snapshots, making provider listing and model visibility more
  deterministic.
- GitHub Actions dependencies now use Node 24 runtime-compatible versions.
- PyPI/TestPyPI publishing now uses PyPI Trusted Publishing / GitHub OIDC with
  split build, publish, and GitHub Release jobs.

### Fixed
- Fixed sandbox timeout cleanup to kill POSIX process groups before falling
  back to the parent process.
- Fixed provider command test isolation around lazy provider initialization.
- Fixed TestPyPI/PyPI release flow so production GitHub Releases are created
  only after a successful PyPI publish.
- Kept trust-boundary warnings visible in user mode while avoiding duplicated
  inline message text across tool modules.

### Tests
- 526 tests passing.
- Added focused coverage for tool-result processing, turn guards,
  ToolRegistry snapshots, delegate execution parity, runtime config access,
  provider store mutation APIs, trust-boundary notices, and publish workflow
  invariants.
- `ruff check .` passing.
- `python -m compileall -q config core pawnlogic tests tools` passing.
- Package build and `twine check` passing.

## [0.0.10] - 2026-06-14

### Added
- Added a repository language policy test that fails when tracked non-`*_zh-CN`
  files contain Chinese text, keeping source, workflows, config, prompts, and
  agent instructions English-only by default.
- Added MCP Roots support for the stdio filesystem server and a configurable
  MCP stderr debug path so startup diagnostics stay controlled.
- Added ToolRegistry snapshot access and a `ToolExecutor` extraction path for
  tool-call parsing, phase routing, handler execution, audited failure
  prechecks, semantic failure recording, and argument normalization.
- Added focused tests for tool routing, tool-call parsing, ToolExecutor data
  contracts, phase switching, audit failure handling, prompt building, context
  window trimming, and run-turn regression behavior.
- Added a local code index tool for source-checkout development workflows.

### Fixed
- Hardened execution-surface defaults: Docker `install_deps` now validates
  package names, URL fetch/browser tools reject unsafe schemes and blocked local
  addresses, browser startup no longer hardcodes `--no-sandbox`, and recursive
  file enumeration filters sensitive paths.
- Fixed streamed-interrupt cleanup so CLI interrupts cancel in-flight streaming
  I/O without leaking interrupt state into later turns.
- Fixed provider runtime initialization by making custom providers load lazily
  through runtime access paths, stabilizing provider/model listing and custom
  provider visibility.
- Fixed sandbox timeout cleanup by starting POSIX subprocesses in a new session
  and killing the process group before falling back to parent-process kill.
- Fixed MCP/provider startup presentation issues by normalizing default custom
  model descriptions and avoiding filesystem server roots warnings.

### Changed
- `AgentSession` now delegates system prompt construction to
  `core/prompt_builder.py`, context-window trimming to
  `core/context_window.py`, tool-call parsing to `core/tool_calls.py`, and
  tool execution helpers to `core/tool_executor.py`.
- Runtime mode and dynamic configuration writes now converge through
  `core.state`, reducing split-brain state between `config` globals and runtime
  session state.
- Tool registration now uses registry snapshots while preserving legacy
  `TOOL_MAP` and `TOOLS_SCHEMA` compatibility for existing callers.
- Delegate sub-agents now read tool schemas and handlers through registry
  snapshots, preserving compatibility while making tool visibility less
  dependent on mutable globals.
- Release automation and project guidance now require changelog-backed GitHub
  release notes and stricter release cleanup checks.

### Tests
- 432 tests passing.
- `ruff check .` passing.
- `python -m compileall -q config core pawnlogic tests` passing.
- Package build, `twine check`, and wheel skill-pack exclusion checks passing.

## [0.0.9] - 2026-06-12

### Added
- Centralized provider/API error formatting in `core/api_errors.py`, covering
  HTTP 401/403/429/500/502/503/504 and transport failures with consistent CLI
  and provider TUI messages.
- Added `RuntimeContext` as the session-owned runtime state object for current
  working directory, workspace path, output sink, mode flags, and dynamic
  configuration.
- Added architecture context documentation in `CONTEXT.md` and ADRs for
  RuntimeContext and shared ProviderRuntime decisions.
- Added SQLite write-contention tests for message autosave, session naming
  updates, and failure-pattern writes.

### Fixed
- Provider API failures now return explicit user-visible errors instead of
  appearing to hang when an API key is rejected, a gateway fails, or a provider
  cannot be reached.
- Stream retry notices are surfaced before final output, and HTTP 403/502 style
  terminal errors now stop the turn cleanly without waiting for more chunks.
- SQLite write paths now share a busy timeout, retry count, and backoff policy
  for locked/busy database errors.

### Changed
- `AgentSession.run_turn` now delegates stream consumption to
  `core/turn_api.py`, keeping turn orchestration separate from model-stream
  parsing.
- Provider CLI commands and the provider TUI now share `core/provider_runtime`
  for connection tests, model fetching, API key saving, and activation state.
- Slash command output is routed through output sinks, preserving human output
  while keeping JSON/eval paths cleaner.
- Ruff checks now include bugbear, simplification, pyupgrade, and Ruff-specific
  hygiene rules, with legacy debt isolated through per-file ignores.
- Run-turn tests now share reusable session and fake-stream helpers instead of
  open-coded stream iterators.

### Tests
- 333 tests passing.
- `ruff check .` passing.
- Documentation heading structure checks passing.

## [0.0.8] - 2026-06-09

### Added
- Fresh installs now generate runtime config templates for environment keys and
  MCP setup, so pip/curl users start with documented local config files.
- Documentation structure checks now guard the English/Chinese README and guide
  heading layout, with `CLAUDE.md` kept as a thin `AGENT.md` wrapper.

### Fixed
- Stabilized interactive `Ctrl+C` handling: in-flight interrupts now show
  immediate feedback, roll back only the current turn, and no longer leak the
  interrupt flag into background auto-naming threads.
- Fixed user-mode streamed output being erased by the thinking spinner during
  multi-chunk responses.
- Fixed restored-history and `Ctrl+Z` prompts that could submit successfully
  but show only token usage when providers returned usage-only, reasoning-only,
  or `choices[].message.content` stream payloads.

### Changed
- Normal interactive mode is now user-friendly by default. Raw tool-call
  arguments, parser diagnostics, reasoning streams, and nonfatal diagnostics are
  shown only in `--debug` mode or after toggling `/mode`.
- Source prompts and user-facing provider/session/workspace command copy were
  normalized to English while keeping Chinese documentation aligned.
- Example MCP configuration now disables the external `fetch` server by default
  because `uvx mcp-server-fetch` can contact PyPI during startup; users can opt
  in explicitly when they need it.
- PyPI wheels and sdists no longer include `skills/`. Local skill packs are now
  source-checkout or user-installed assets; installed users use
  `~/.pawnlogic/skills` when they add packs explicitly.
- Documentation now distinguishes source-checkout skill packs from pip/curl
  runtime data.

### Tests
- 305 tests passing.
- `ruff check .`, source compile checks, package build, `twine check`, and
  wheel/sdist skill-exclusion checks passing.

## [0.0.7] - 2026-06-08

### Added
- `install.sh` one-line installer that creates an isolated venv under
  `~/.local/share/pawnlogic`, installs the official package with pip, and
  writes a permission-safe `~/.local/bin/pawn` launcher.
- Deployment tests for `python main.py --help`, `python -m pawnlogic --help`,
  fresh-venv `pip install .`, and the generated `pawn` command.

### Changed
- `main.py` is now a thin source-checkout compatibility wrapper. The single
  CLI runtime implementation lives in `pawnlogic/cli.py`, and `pawn.sh` now
  launches `python -m pawnlogic`.
- README, README_zh-CN, GUIDE, GUIDE_zh-CN, AGENT, CLAUDE, and CONTRIBUTING now
  document pip as the official install path and `install.sh` as a pip-based
  installer wrapper.

### Tests
- 279 tests passing.
- `ruff check .` passing.

---

## [0.0.6] - 2026-06-07

### Fixed
- **`first_run` gate no longer requires `~/.pawnlogic/.env` to exist** when
  API keys are injected via process environment variables (Docker, CI, K8s
  deployments). The pre-fix check short-circuited on `not _ENV_PATH.exists()`,
  blocking users who never wrote a key file even though their keys were in
  the process env. Custom providers from `custom_providers.json` are now
  recognised on the same footing as built-in providers — `_has_any_api_key()`
  uses no hardcoded provider names.
- **Top-level `main` module name conflict resolved** for installed wheels:
  the `pawn` console script now targets `pawnlogic.cli:run`, and the wheel no
  longer ships `main.py` as an importable top-level module. The source checkout
  keeps a small root `main.py` compatibility wrapper for `python main.py` and
  legacy tests.

### Added
- Two regression tests in `tests/test_deployment_friendly.py` for the
  `first_run` gate (process-env-only key; custom-provider-only key). The
  tests fail when reverted against the pre-0.0.6 code.
- `pawnlogic[ctf]` optional extra (`pwntools`, `ROPgadget`, `ropper`) for
  users who want CTF tooling dependencies.
- `Development Status :: 4 - Beta` classifier on PyPI; `Documentation` URL
  in `[project.urls]` pointing at `GUIDE.md`.
- `docker-compose.test.yml` + `Dockerfile.test` + `.dockerignore` for
  isolated smoke testing (`docker compose -f docker-compose.test.yml run
  --rm smoketest`); the smoke harness hits a real provider API and asserts a
  recognisable response.

### Changed
- **Default wheel is now ~254 KB** (was ~1.7 MB) — `skills/ctf_*/` are
  excluded from the default wheel via `[tool.setuptools.packages.find]
  exclude`; install with `pip install pawnlogic[ctf]` for CTF tooling
  dependencies and install skill packs explicitly when needed.
- `requirements.txt` removed; `pip install -e .` is the single source of
  truth. README, README_zh-CN, GUIDE, GUIDE_zh-CN, and `pawn.sh` all updated.
- README "What's New" sections now link to `CHANGELOG.md` instead of being
  re-edited each release.
- `.env.example` clarifies that `XIAOMI_API_KEY` is for a custom provider
  registered in `~/.pawnlogic/custom_providers.json`, not a built-in.
- Workflow header comments no longer pin a specific version number.

### Tests
- 217 tests passing (was 215; +2 regression tests).
- `ruff check .` passing.

---

## [0.0.5] - 2026-06-06

### Added
- `PAWNLOGIC_HOME` runtime directory override for isolating config, logs,
  workspace files, MCP assets, custom providers, and tests.
- `MCP_ENABLED=false` startup switch to skip external MCP loading in test and
  constrained environments.
- Regression tests for runtime path isolation and MCP startup disabling.
- Focused unit coverage for memory, persistence, API client parsing/circuit
  breaker logic, and file patch helpers.
- Deployment-friendly startup regression tests for `.venv` discovery, missing
  HOME fallback, first-run JSON behavior, wizard model selection, and `.env`
  permissions.
- Latest built-in model aliases for OpenAI GPT-5.5 / GPT-5.4, Claude Opus 4.6,
  and DeepSeek V4.

### Fixed
- **Code audit — 5 bugs fixed:**
  - `core/api_client.py`: bare `except:` in `parse_sse_delta` → `except Exception:`
    (previously swallowed `SystemExit`/`KeyboardInterrupt`)
  - `core/persistence.py`: `session.model["id"]` crash in `memorize()` →
    `MODELS.get(session.model_alias, ...)` (session has `model_alias` string, not dict)
  - `tools/file_ops.py`: `_apply_patch_blocks` and `tool_patch_file` mode B bypassed
    workspace redirection — added `_resolve_write_path()` calls
  - `core/memory.py`: `search_knowledge` did full table scan in Python →
    SQL `LIKE` filtering at DB level
  - `main.py`: `first_run_wizard()` called `input()` in CI despite API keys set —
    added `PAWNLOGIC_TEST_MODE` guard to skip wizard/key prompts
- E2E tests no longer rename or depend on the user's real
  `~/.pawnlogic/mcp_configs.json`.
- Replace remaining bare `except:` handlers in `core/` and `tools/` so
  `KeyboardInterrupt` and `SystemExit` are not swallowed.
- Make first-run setup friendlier for non-technical users: preserve real
  `SystemExit` exit codes, return clean JSON errors before interactive setup,
  secure generated `.env` files with `0600`, and automatically start with the
  model selected in the wizard.
- Improve startup portability with `.venv` launcher support, `readlink -f`
  fallback, Python 3.10+ checks, missing-HOME fallback, and writable runtime
  directory checks before SQLite initialization.
- Hide CTF tool status on normal startup unless relevant tools are installed,
  and make browser optional dependency errors point to `pawnlogic[browser]`.
- Document the isolated test command in `CONTRIBUTING.md`.

### Tests
- Full suite: 208 tests passing.
- `ruff check .` passing with the configured lint rules.

---

## [0.0.4] - 2026-05-26

### Added
- `--eval <prompt>` single-shot execution mode (non-interactive)
- `--json` machine-readable output (NDJSON) and `--session <id>` flags
- `HumanSink` / `JsonSink` output abstraction (`core/output.py`)
- JSON output for `/sessions`, `/provider list`, `/keys`

### Fixed
- Force loguru stderr level to WARNING in `--json` mode so INFO/DEBUG
  log lines never pollute the NDJSON consumer

### Tests
- 7 new tests for `--eval` flow and JSON command output

---

## [0.0.3] - 2026-05-26

### Refactor
- Extract all 56 slash commands from `main.py` into `core/commands/`
  (system / session / provider / workspace / tools)
- `main.py` reduced from 3192 → 1102 lines (−65.5%)

### Tests
- Add dispatch registry and routing tests for `core/commands/`
  (179 tests total)

---

## [0.0.2] - 2026-05-25

### Fixed
- `mcp` missing from dependencies causing crash on startup
- `mcp_client_manager.py` bare import now guarded with try/except
- Add `docker` optional dependency declaration

---

## [0.0.1] - 2026-05-25

### Fixed
- `NameError: CYAN` in `docker_sandbox.py` — `tool_pwn_container list` action crashed at runtime due to missing import
- `ValueError('empty naming response')` for reasoning models (DeepSeek V4 Flash) — naming requests now use `max_tokens=512` and suppress the reasoning chain via system prompt

### Changed
- **Single source of truth for version** — `VERSION` is defined only in `config/paths.py`; `pyproject.toml` reads it dynamically; all runtime references auto-follow
- **Project directory renamed** from `pawnlogic` to `pawnlogic`
- Removed all hardcoded version strings from comments and docstrings throughout the codebase
- Removed 49 unused imports and dead local variables across `core/` and `tools/` (ruff F401/F811/F841)

### Added
- `CHANGELOG.md`, `SECURITY.md` — standard open-source project files
- `skills/heap_exploit/manifest.json` — `SkillScanner` was silently skipping this skill pack
- `.aiderignore` added to `.gitignore`
- Version badge in README pointing to `config/paths.py` as the canonical version source
- Issue and PR templates under `.github/`

### Documentation
- Rewrote `README.md` and `README_zh-CN.md` with accurate model list, provider table, and project structure

---

## [0.0.0] - 2026-05-18

### Added
- Initial public release
- Multi-provider routing (DeepSeek / OpenAI / Anthropic + custom OpenAI-compatible)
- SQLite session persistence with full-text search, tagging, linking
- RAG knowledge base (`/memorize`, `/knowledge`)
- GSA (Global Skills Archive) with FSRS spaced-repetition scoring
- MCP tool integration (Tavily, Playwright, Filesystem, Fetch)
- Docker sandbox (`run_code_docker`, `pwn_container`, Airlock)
- CTF/Pwn toolchain (GDB automation, ROP chain, libc leak resolution)
- Spec-driven planning with `<plan>` XML gate (CoT Guard)
- Workspace management with auto-naming and cleanup
- `prompt_toolkit` TUI with fuzzy completion and bottom toolbar
- `rich` Markdown rendering for agent output
