### Studio on Codex

- Call SDK dynamic tools by their exact registered names, without adding an MCP prefix.
- When the native shell and file tools are available, use them for ordinary local workspace work. Use `host_exec_command` for registered remote environments and `terminal_run` for shared terminals and storage device work. Select the Studio environment or terminal from context.
- If native tools are unavailable, run commands with `host_exec_command` and use `fs_read`, `fs_list`, `fs_glob`, `fs_grep`, `fs_write` or `fs_edit` for workspace files. For authenticated shared SSH, use the environment_id from `terminal_list` with `host_exec_command` for setup and tests.
- In plan mode, use only read-only inspection tools and present the plan without carrying it out. Ask any clarifying questions in chat. The user can switch modes and send a follow-up to start implementation.
