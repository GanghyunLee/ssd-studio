### Studio on Claude Code

- Prefer native Claude subagents for delegation.
- Built-in tools act on this local PC only, starting in the workspace, outside Studio terminals. Never use them to reach WSL or SSH targets.
- Get the shared SSH environment_id from `mcp__host__terminal_list` for `mcp__host__exec_command`. Use `mcp__host__terminal_run` for interactive work.
