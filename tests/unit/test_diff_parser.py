"""
tests/unit/test_diff_parser.py
Unit tests for the diff chunking logic.
"""
import pytest

from app.services.diff_parser import DiffSegment, chunk_diff, prepare_diff_segments
from app.services.github_client import DiffChunk


def make_chunk(file_path: str, lines: int = 10, status: str = "modified") -> DiffChunk:
    patch = "\n".join(
        [f"@@ -1,{lines} +1,{lines} @@"]
        + [f"+line {i}" for i in range(lines)]
    )
    return DiffChunk(
        file_path=file_path,
        patch=patch,
        additions=lines,
        deletions=0,
        status=status,
    )


class TestChunkDiff:
    def test_small_diff_single_segment(self):
        chunk = make_chunk("foo.py", lines=50)
        segments = chunk_diff(chunk, chunk_size=150)
        assert len(segments) == 1
        assert segments[0].is_last_chunk is True
        assert segments[0].chunk_index == 0

    def test_large_diff_multiple_segments(self):
        chunk = make_chunk("big.py", lines=400)
        segments = chunk_diff(chunk, chunk_size=150)
        assert len(segments) > 1
        assert segments[-1].is_last_chunk is True
        # All except last are not last
        for seg in segments[:-1]:
            assert seg.is_last_chunk is False

    def test_file_path_preserved(self):
        chunk = make_chunk("src/app/models.py")
        segments = chunk_diff(chunk)
        for seg in segments:
            assert seg.file_path == "src/app/models.py"


class TestPrepareDiffSegments:
    def test_removes_deleted_files(self):
        chunks = [
            make_chunk("added.py", status="added"),
            make_chunk("removed.py", status="removed"),
        ]
        segments = prepare_diff_segments(chunks)
        paths = {s.file_path for s in segments}
        assert "removed.py" not in paths
        assert "added.py" in paths

    def test_respects_ignored_paths(self):
        chunks = [
            make_chunk("src/main.py"),
            make_chunk("tests/test_main.py"),
            make_chunk("docs/readme.md"),
        ]
        segments = prepare_diff_segments(chunks, ignored_paths=["tests/**", "docs/**"])
        paths = {s.file_path for s in segments}
        assert "src/main.py" in paths
        assert "tests/test_main.py" not in paths
        assert "docs/readme.md" not in paths

    def test_empty_diff_returns_no_segments(self):
        segments = prepare_diff_segments([])
        assert segments == []
