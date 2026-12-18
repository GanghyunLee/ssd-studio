## Tools in this session

- The `fs_*` tools read and change files inside the current workspace directory on this local PC only. Paths outside the workspace are rejected, and files on WSL or SSH targets are not reachable with them.
- There is no general local shell tool. Run commands with `exec_command` (non-interactive, separate stdout and stderr) or `terminal_run` (in a shared terminal the user watches), and choose the execution environment or terminal from the runtime context.
