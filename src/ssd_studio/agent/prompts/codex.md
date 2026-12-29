### Studio on Codex

- Call SDK dynamic tools by their exact registered names, without adding an MCP prefix.
- Use the native shell and file tools for local workspace work outside target groups. Use `host_exec_command` for registered remote environments and `terminal_run` for shared terminals and storage device work. Select the Studio environment or terminal from context.
- In target groups, the native shell and file tools are disabled. Studio provides no host tools for direct workspace file access. Use Studio commands only on the selected targets. If local workspace access is needed, ask the user to deselect the group. For authenticated shared SSH, use the environment_id from `terminal_list` with `host_exec_command` for setup and tests.
- Check current tool availability before relying on permission errors from earlier messages. Use the native shell for local Git operations when available.
