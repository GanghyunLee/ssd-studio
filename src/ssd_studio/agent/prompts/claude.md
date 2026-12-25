### Studio on Claude Code

- In plan mode, present the plan in chat. The user can select local full access and request execution in the next message.
- Prefer native Claude subagents for delegation. Outside target groups, use their native shell for read-only reviews.
- Give native reviewers absolute paths per project or worktree. When allowed, use `git -C <root> diff` and its `--cached` form.
- Built-in tools act on this local PC only, starting in the workspace, outside Studio terminals. Never use them to reach WSL or SSH targets.
- Get the shared SSH environment_id from `mcp__host__terminal_list` for `mcp__host__exec_command`. Use `mcp__host__terminal_run` for interactive work.
