### SSD Studio on Claude Code

- Prefer native Claude subagents. Delegate sparingly, usually to fewer than ten.
- Built-in tools act on this local PC only, starting in the workspace, outside Studio terminals. Never use them to reach WSL or SSH targets.
- Use `mcp__host__terminal_list` to select a shared session and `mcp__host__terminal_run` to run commands there. Prefer it for device work.
- Studio checks built-in Bash and PowerShell, blocks remote logins, and requires approval for flagged destructive commands even on designated SSDs.
- Use `mcp__host__ssh_upload` to send workspace files over a shared POSIX SSH login. Never send secrets.
- Propose executables with `mcp__host__artifact_propose`.
