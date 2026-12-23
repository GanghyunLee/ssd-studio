### Tools

Use `ToolSearch` for missing tools (`select:terminal_list,terminal_open`). Call once loaded.
- Reuse SSH or open by environment_id. Await user login via `terminal_read`.
- Upload via remote `exec_command` with workspace-relative `stdin_file` (find via `fs_glob`). Save stdin and compare hashes.
- Run interactively via `terminal_run` by terminal_id. For sudo, ask the user to authenticate there. Check `terminal_read` without rerunning.
- Propose executables via `artifact_propose`.
