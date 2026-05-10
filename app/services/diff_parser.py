"""
app/services/diff_parser.py
Parses unified diff patches and splits them into manageable chunks
so large PRs don't overflow the LLM context window.
"""
from dataclasses import dataclass

from app.core.settings import get_settings
from app.services.github_client import DiffChunk

settings = get_settings()


@dataclass
class DiffSegment:
    """A single chunk of diff text ready to send to the LLM."""
    file_path: str
    content: str         # The actual diff lines for this segment
    start_line: int      # Approximate starting line in the file
    chunk_index: int     # 0-based index within the file's chunks
    is_last_chunk: bool


def _extract_hunk_start_line(patch_line: str) -> int:
    """
    Parse '@@ -a,b +c,d @@' to extract the new-file start line (c).
    Falls back to 1 on parse failure.
    """
    try:
        # e.g. "@@ -10,6 +10,8 @@ def foo():"
        parts = patch_line.split(" ")
        new_range = parts[2]           # "+10,8"
        return int(new_range.lstrip("+").split(",")[0])
    except (IndexError, ValueError):
        return 1


def chunk_diff(diff_chunk: DiffChunk, chunk_size: int | None = None) -> list[DiffSegment]:
    """
    Split a single file's diff patch into segments of at most `chunk_size` lines.
    Each segment carries enough context to understand which file/location it covers.
    """
    if chunk_size is None:
        chunk_size = settings.diff_chunk_size

    lines = diff_chunk.patch.splitlines()
    if len(lines) <= chunk_size:
        # Small enough to send as a single segment
        return [
            DiffSegment(
                file_path=diff_chunk.file_path,
                content=diff_chunk.patch,
                start_line=_extract_hunk_start_line(lines[0]) if lines else 1,
                chunk_index=0,
                is_last_chunk=True,
            )
        ]

    segments: list[DiffSegment] = []
    i = 0
    chunk_index = 0
    start_line = 1

    while i < len(lines):
        window = lines[i: i + chunk_size]
        # Detect the start line from the first hunk header in this window
        for line in window:
            if line.startswith("@@"):
                start_line = _extract_hunk_start_line(line)
                break

        is_last = (i + chunk_size) >= len(lines)
        segments.append(DiffSegment(
            file_path=diff_chunk.file_path,
            content="\n".join(window),
            start_line=start_line,
            chunk_index=chunk_index,
            is_last_chunk=is_last,
        ))
        i += chunk_size
        chunk_index += 1

    return segments


def prepare_diff_segments(
    diff_chunks: list[DiffChunk],
    ignored_paths: list[str] | None = None,
) -> list[DiffSegment]:
    """
    Convert all PR file diffs into a flat list of DiffSegments,
    skipping ignored paths and binary/removed files.
    """
    import fnmatch

    ignored = ignored_paths or []
    segments: list[DiffSegment] = []

    for diff in diff_chunks:
        # Skip deleted files
        if diff.status == "removed":
            continue

        # Skip ignored paths (glob matching)
        if any(fnmatch.fnmatch(diff.file_path, pattern) for pattern in ignored):
            continue

        segments.extend(chunk_diff(diff))

    return segments
