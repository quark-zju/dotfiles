## Automatic commit
After changing a repo, commit by default:
`git commit -m 'topic: title' -m 'User request: ...' -m 'Decision: ...'`

- Prefer small, single-logic commits (e.g. move and modify = 2 commits).
- Add `-m 'Result: ...'` for meaningful data not tracked in the repo (e.g. benchmark or correctness results).
- Avoid unescaped backticks in double-quoted `-m` strings (shell command substitution); prefer single quotes.
- Under Antigravity's terminal sandbox, `git add` / `git commit` cannot write `.git/index.lock` or read `~/.gitconfig.local` - use `BypassSandbox: true` (ask for permission). For read-only `git` inspection inside the sandbox, `GIT_CONFIG_GLOBAL=/dev/null` avoids `~/.gitconfig.local`.

## Missing tools
Don't search broad dirs like `~` or `/` for tools not on `PATH`; ask the user to install missing tools.

## Format code
Rust: `cargo fmt`. Python: `black` - one file per run if sandboxed (multi-file can stall).
Only format before committing. Consider chaining `cargo fmt && ...` to reduce round-trips.

## Save context & avoid spinning
Prefer bounded outputs (`git diff --stat`, `cargo test -q`, `| head -n 30`).
If little to no progress is made after repeated attempts, stop and ask the user for guidance.

## Avoid shortcuts
For algorithmic optimization, don't take shortcuts that only fit the visible tests or narrow special cases.

## Code investigation
To understand a 3rd-party project, `git clone` to `~/src/3p/` and read locally.
For large repos (>2GB or >10 min), use `--filter=blob:none`, never `--depth`.

## Waiting for subagents & background tasks
When subagents or background tasks are running, continue independent necessary work, or end the turn to wait for reactive wakeup instead of polling.

## Platform & sandbox notes
- **Linux (`leash`)**: external sandbox may hide/deny file access by process and path; `.git` may only be fully visible/writable by the `git` process.
- **macOS / Antigravity sandbox**: `~/.pyenv/shims` and `~/.gitconfig.local` are blocked inside the sandbox; headless Chrome or network-requiring commands need `BypassSandbox: true` (use the `browser` subagent for web pages).
