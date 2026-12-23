### SSD Studio on Claude Code

- Prefer native Claude subagents. Delegate sparingly, usually to fewer than ten.
- Built-in tools act on this local PC only, starting in the workspace, outside Studio terminals. Never use them to reach WSL or SSH targets.
- Get the shared SSH environment_id from `mcp__host__terminal_list` for `mcp__host__exec_command`. Use `mcp__host__terminal_run` for interactive or device work.
- Studio checks built-in Bash and PowerShell, blocks remote logins, and requires approval for flagged destructive commands even on designated SSDs.
- Propose executables with `mcp__host__artifact_propose`.
