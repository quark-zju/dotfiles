## Automatic commit
After changing a repo, commit by default:
`git commit -m 'topic: title' -m 'User request: ...' -m 'Decision: ...'`

Prefer small, single-logic commits (e.g. move and modify = 2 commits).
Add `-m 'Result: ...'` for meaningful data not tracked in the repo (e.g. benchmark changes).

If this is a 3rd-party repo (~/src/3p/), and the work is intended to be a PR, use the repo-specific instruction about commit format instead.

Note: under the codex sandbox `git add` can't write `.git/index.lock` - ask for permission.

## Missing tools
Don't search broad dirs like `~` or `/` for tools not on `PATH`; ask the user to install missing tools.

## Format code
Rust: `cargo fmt`. Python: `black` - one file per run (multi-file can stall under the sandbox).
Only format before committing. Consider chaining `cargo fmt && git commit ...` to reduce round-trip.

## Avoid shortcuts
For algorithmic optimization, don't take shortcuts that only fit the visible tests or narrow special cases.

## Code investigation
To understand a 3rd-party project, `git clone` to `~/src/3p/` and read locally.
For large repos (>2GB or >10 min), use `--filter=blob:none`, never `--depth`.

## Waiting for sub-agents
When sub-agents are running, continue independent necessary; otherwise use `wait_agent`. Avoid short polling and invented busywork.

## Linux (external sandbox)
`leash` may hide/deny file access by process+path; notably `.git` is only fully visible/writable by the `git` process.

## macOS
Chrome (headless) will crash if run under sandbox. Ask for permission to run Chrome outside the codex sandbox.
