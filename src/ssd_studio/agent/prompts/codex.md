### SSD Studio on Codex

- Call SDK dynamic tools by their exact registered names, without adding an MCP prefix.
- Use `host_exec_command` for non-interactive commands and `terminal_run` for shared terminals. Select the environment or terminal from context. The Codex native shell is disabled.
- Use `fs_read`, `fs_list`, `fs_glob`, and `fs_grep` to inspect the local workspace. Use `fs_write` or `fs_edit` for file changes through the approval gate. For authenticated shared SSH, use the environment_id from `terminal_list` with `host_exec_command` for setup and tests.
- Propose executables with `artifact_propose`.
- In plan mode, use only read-only inspection tools and present the plan without carrying it out. Ask any clarifying questions in chat. The user can switch modes and send a follow-up to start implementation.
