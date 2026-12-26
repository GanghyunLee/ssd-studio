import pytest

from ssd_studio.services import git_parsing
from ssd_studio.services.git_models import GitRepository


@pytest.mark.parametrize("flagged", [False, True])
def test_index_keeps_all_module_boundaries_but_only_stage_zero_targets(flagged: bool) -> None:
    oid = b"a" * 40
    entries = [
        b"h 100644 " + oid + b" 0\tfile\tone",
        b"M 160000 " + oid + b" 2\tlib/conflict",
        b"M 160000 " + oid + b" 3\tlib/conflict",
        b"H 160000 " + oid + b" 0\tlib/has spaces",
        b"H 100644 " + oid + b" 0\t160000 regular",
    ]
    raw = b"".join((entry if flagged else entry[2:]) + b"\0" for entry in entries)
    index = git_parsing.parse_index(raw, flagged=flagged)
    assert index.module_paths() == {"lib/conflict", "lib/has spaces"}
    assert index.links == {"lib/has spaces": oid.decode()}
    assert index.hidden == ([b"file\tone"] if flagged else [])


def test_summary_counts_each_staged_gitlink_once() -> None:
    row = GitRepository()
    raw = (
        b"# branch.oid (initial)\0# branch.head main\0# branch.ab +2 -3\0"
        b"1 T. N... 160000 100644 100644 old new lib/replaced\0"
    )
    staged = (
        b":160000 100644 old new T\0lib/replaced\0"
        b":000000 160000 old new A\0lib/new\0"
        b":160000 000000 old new D\0lib/gone\0"
    )
    git_parsing.summarize(row, raw, staged)
    assert (row.head, row.branch, row.ahead, row.behind) == ("", "main", 2, 3)
    assert row.changed == row.staged == 3


def test_refs_keep_annotated_tag_object_and_follow_the_checked_out_branch() -> None:
    refs = (
        b"refs/heads/main\0head\0\0\0origin\0refs/heads/stable\n"
        b"refs/remotes/origin/HEAD\0head\0\0refs/remotes/origin/main\0\0\n"
        b"refs/tags/v1\0tag\0commit\0\0\0\n"
    )
    parsed, remote, upstream = git_parsing.parse_refs(refs, "main")
    assert (remote, upstream) == ("origin", "stable")
    assert [(ref.name, ref.oid, ref.object_oid) for ref in parsed] == [
        ("refs/heads/main", "head", "head"),
        ("refs/tags/v1", "commit", "tag"),
    ]
