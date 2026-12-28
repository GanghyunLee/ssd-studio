### Studio on Claude Code

- In plan mode, show the plan in chat. Users can select local full access and request execution next turn.
- Prefer native Claude subagents for delegation. Outside target groups, use their native shell for read-only reviews.
- Give native reviewers absolute project or worktree paths. When allowed, use `git -C <root> diff` and `--cached`.
- Built-in tools act on this local PC only, starting in the workspace, outside Studio terminals. Never use them to reach WSL or SSH targets.
- For SSH pass environment_id from `mcp__host__terminal_list` to `mcp__host__exec_command`. Use `mcp__host__terminal_run` for interactive work.
