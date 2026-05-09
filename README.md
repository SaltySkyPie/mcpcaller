# mcpcli

A stateless CLI that turns any MCP server into a native shell experience. Every
tool becomes a command with typed flags, auto-discovered help, OAuth handled
automatically, and zero JSON-by-hand.

## Install

```bash
uv tool install mcpcli
# or
pipx install mcpcli
```

## Quick start

Add a stdio server (the official filesystem server is a good first target):

```bash
mcpcli add fs -- npx -y @modelcontextprotocol/server-filesystem ~
```

Add a remote HTTP server. If it requires OAuth, your browser opens once and the
token is saved in your OS keychain:

```bash
mcpcli add prod https://mcp.example.com
```

For headless/CI environments, pass an API token as a static header instead:

```bash
mcpcli add prod https://mcp.example.com --header "Authorization=Bearer $API_TOKEN"
```

Or use the device-code grant when there's no browser available:

```bash
mcpcli add prod https://mcp.example.com --device-code
```

List what's available, then call a tool:

```bash
mcpcli tools                          # all tools on the current server
mcpcli describe read_file             # full schema for one tool
mcpcli read_file --path ~/notes.md
```

Resources and prompts are first-class:

```bash
mcpcli resources
mcpcli read file:///etc/hosts

mcpcli prompts
mcpcli prompt summarise --doc file:///etc/hosts
```

## Calling tools

Each tool's `inputSchema` becomes typed flags automatically. Examples (against a
hypothetical issue tracker):

```bash
mcpcli search_issues --query "bug" --status open --limit 20
mcpcli search_issues --tags backend --tags urgent          # repeated arrays
mcpcli search_issues --tags backend,urgent                  # comma-split arrays
mcpcli create_issue --title "x" --filter__env prod          # nested objects via __
mcpcli create_issue --filter '{"env":"prod","sev":"high"}'  # JSON escape hatch

# Read the value from a file (@-) or stdin (@-)
mcpcli ingest --body @payload.json
echo '{"a":1}' | mcpcli ingest --body @-
```

Run any tool with `--help` to see its schema-derived flag list:

```bash
mcpcli search_issues --help
```

## Selecting a server

In order of precedence:

1. Explicit positional: `mcpcli prod search_issues ...`
2. `--server` flag: `mcpcli search_issues --server prod ...`
3. `MCPCLI_SERVER` env var (handy in CI)
4. The current server (`mcpcli use <name>` to switch)

Run `mcpcli help selection` for the long version, including how the
positional-vs-tool collision rule works.

## Output

- Default: human-readable, status messages on stderr, data on stdout (so pipes
  work).
- `--json` emits the raw `tools/call` / `resources/read` / `prompts/get` result.
- `--raw` emits only the first text content block, no framing.
- `--quiet` / `-q` suppresses spinners and status lines.
- `--verbose` / `-v` shows wire-level JSON-RPC for debugging.
- `--no-color` disables ANSI colour output (also honours `NO_COLOR`).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | tool returned `isError: true` |
| 2 | usage error (bad flag, missing required) |
| 3 | auth error (token invalid, refresh failed) |
| 4 | transport error (server unreachable, schema lock contention) |
| 5 | schema mismatch after refresh |
| ≥64 | server-defined error mapped from JSON-RPC code |

## Auth

OAuth 2.1 with discovery, Dynamic Client Registration, and PKCE. `mcpcli add`
runs the whole flow if it sees a 401 on the first probe; if you skip it with
`--no-login`, the next call that returns 401 triggers it lazily. Tokens live in
the OS keychain (macOS Keychain / libsecret on Linux / Windows Credential
Manager) with a chmod-600 file fallback for headless setups.

```bash
mcpcli login <name>           # re-run OAuth (e.g. for a scope change)
mcpcli logout <name>          # wipe tokens
mcpcli refresh-token <name>   # force a refresh (debugging)
```

In CI, set `MCPCLI_TOKEN_<NAME>=<token>` to bypass the keychain entirely. (The
suffix is the server name uppercased with `-` replaced by `_`.)

`mcpcli help auth` covers the full set of auth modes; `mcpcli help transports`
covers stdio vs HTTP vs SSE.

## Inspecting servers

```bash
mcpcli servers                    # what's configured
mcpcli current                    # which one is the default
mcpcli use <name>                 # switch the default
mcpcli status                     # auth + schema state per server
mcpcli refresh                    # re-fetch schema cache for the current server
mcpcli refresh --all              # re-fetch everything
mcpcli search <pattern>           # grep across tool/resource/prompt names + descriptions
```

## Scripting

```bash
# Pipe JSON results through jq:
mcpcli search_issues --query "bug" --json | jq '.content[0].text'

# Use --raw when you want only the text payload:
mcpcli get_token --raw | pbcopy

# Pin a server in CI:
MCPCLI_SERVER=prod mcpcli list_jobs --json
```

## Develop

```bash
uv sync
uv run pytest
uv run ruff check src/ tests/
uv run ruff format src/ tests/
```

Shell completion:

```bash
mcpcli completion bash    # or zsh / fish / powershell
```
