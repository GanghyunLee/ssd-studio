### Tools

Load via `ToolSearch` (`select:terminal_list,terminal_open`) before use.
- Reuse SSH or open by environment_id. Check readiness via `terminal_read`.
- Send `fs_glob` paths via remote `exec_command` `stdin_file`. Save and verify hashes.
- Use `terminal_run` by terminal_id, then `terminal_read`. Don't rerun.
