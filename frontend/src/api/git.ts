export interface GitFile {
  path: string;
  staged: string;
  working: string;
  conflict: boolean;
  deleted_side: "" | "ours" | "theirs" | "both";
  sub: string;
}

export interface GitModule {
  path: string;
  index: string;
  head: string;
  branch: string;
  dirty: boolean;
  error: string;
}

export interface GitCommit {
  reachable_from_head: boolean;
  oid: string;
  parents: string[];
  subject: string;
  author: string;
  date: string;
}

export interface GitRef {
  name: string;
  oid: string;
}

interface BranchStatus {
  head: string;
  branch: string;
  upstream: string;
  ahead: number;
  behind: number;
}

export interface GitRepository extends BranchStatus {
  repo: string[];
  initialized: boolean;
  error: string;
  index: string;
  changed: number;
  working: number;
  untracked: number;
  staged: number;
  conflicts: number;
}

export interface GitStatus extends BranchStatus {
  upstream_remote: string;
  upstream_branch: string;
  root: string;
  version: string;
  operation: string;
  refs: GitRef[];
  remotes: string[];
  remote_urls: Record<string, string[]>;
  stashes: GitRef[];
  modules: GitModule[];
  commits: GitCommit[];
  more: boolean;
  files: GitFile[];
}

export interface DiffSelection {
  kind: "working" | "staged" | "commit" | "stash";
  path?: string;
  oid?: string;
}

export type GitDiffQuery = DiffSelection | { kind: "merge"; base: string; oid: string; path?: string };

export interface GitDiff {
  files: string[];
  hunks: string[];
  patch: string;
  message: string;
}

export type GitAction = "init" | "clone" | "stage" | "unstage" | "stage-all" | "unstage-all"
  | "stage-hunk" | "unstage-hunk" | "stage-modules" | "rebase"
  | "discard" | "ours" | "theirs" | "commit" | "amend" | "switch" | "branch" | "track"
  | "delete-branch" | "merge" | "abort" | "continue" | "cherry-pick" | "revert" | "reset" | "tag"
  | "delete-tag" | "stash" | "apply" | "pop" | "drop" | "fetch" | "pull" | "push"
  | "add-remote" | "set-remote" | "remove-remote" | "add-module" | "sync" | "update" | "update-remote";
