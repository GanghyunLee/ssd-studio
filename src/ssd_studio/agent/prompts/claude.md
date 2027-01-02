### Studio on Claude Code

- Show plans in chat. Users can request execution next turn with local full access.
- Prefer native Claude subagents for delegation. Outside target groups, use their native shell for read-only reviews.
- Give reviewers absolute roots. If allowed, use `git -C <root> diff` and `--cached`.
- Built-ins act on this local PC only, from the workspace outside Studio terminals. Never access WSL or SSH with them.
- SSH uses environment_id from `mcp__host__terminal_list` with `mcp__host__exec_command` or interactive `mcp__host__terminal_run`.
