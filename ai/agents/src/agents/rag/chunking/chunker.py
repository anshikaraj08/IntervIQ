"""Chunker (D45-D47): cuts a source file into chunks for embedding.

Python, JS, TS, Go and Java are parsed with tree-sitter into one chunk per
function or class. Code outside any symbol, symbols longer than max_lines, and
every other file are cut into overlapping line windows. A chunk over max_chars
(long lines, such as tables or minified code) is split again until it fits (D129).
Parsing never runs repo code.
"""

from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

import tree_sitter_go
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from ..config import ChunkerLimits

_GRAMMARS = {
    "python": tree_sitter_python.language,
    "javascript": tree_sitter_javascript.language,
    "typescript": tree_sitter_typescript.language_typescript,
    "tsx": tree_sitter_typescript.language_tsx,
    "go": tree_sitter_go.language,
    "java": tree_sitter_java.language,
}

_EXTENSIONS = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".java": "java",
}

_JS_SYMBOLS = {
    "function_declaration",
    "generator_function_declaration",
    "class_declaration",
    "method_definition",
}
_TS_SYMBOLS = _JS_SYMBOLS | {"abstract_class_declaration", "interface_declaration"}

# Node types that become a chunk of their own.
_SYMBOLS = {
    "python": {"function_definition", "class_definition", "decorated_definition"},
    "javascript": _JS_SYMBOLS,
    "typescript": _TS_SYMBOLS,
    "tsx": _TS_SYMBOLS,
    "go": {"function_declaration", "method_declaration", "type_declaration"},
    "java": {
        "class_declaration",
        "interface_declaration",
        "enum_declaration",
        "record_declaration",
        "method_declaration",
        "constructor_declaration",
    },
}


@dataclass(frozen=True, slots=True)
class Chunk:
    path: str  # posix, relative to the repo root
    start_line: int  # 1-based, inclusive
    end_line: int
    text: str
    language: str | None = None
    symbol: str | None = None


def chunk_file(root: Path, rel: Path, limits: ChunkerLimits) -> list[Chunk]:
    """Chunk one file picked by list_source_files."""
    return chunk_source(rel.as_posix(), (root / rel).read_bytes(), limits)


def chunk_source(path: str, source: bytes, limits: ChunkerLimits) -> list[Chunk]:
    """Chunk a file's bytes. `path` only names the file and picks the language."""
    # Split on "\n" only, as tree-sitter does, so line numbers match.
    text = source.decode("utf-8", errors="replace")
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    language = _EXTENSIONS.get(Path(path).suffix.lower())
    symbols = _symbols(source, language, limits.max_lines) if language else []

    chunks = []
    covered = -1  # last 0-based line inside a chunk
    for start, end, name in symbols:
        for s, e in _windows(lines, covered + 1, start - 1, limits):
            chunks.append(_chunk(path, lines, s, e, language))
        chunks.append(_chunk(path, lines, start, end, language, name))
        covered = max(covered, end)
    for s, e in _windows(lines, covered + 1, len(lines) - 1, limits):
        chunks.append(_chunk(path, lines, s, e, language))
    return [part for c in chunks for part in _fit(c, limits.max_chars)]


@cache
def _parser(language: str) -> Parser:
    return Parser(Language(_GRAMMARS[language]()))


def _symbols(
    source: bytes, language: str, max_lines: int
) -> list[tuple[int, int, str | None]]:
    """(start, end, name) of the outermost symbols that fit in max_lines, 0-based rows.

    A symbol that is too long is opened up to find smaller ones inside it.
    The walk uses a stack, not recursion, so deeply nested input can't overflow.
    """
    types = _SYMBOLS[language]
    found = []
    stack = [_parser(language).parse(source).root_node]
    while stack:
        for child in stack.pop().children:
            start, end = child.start_point.row, child.end_point.row
            if child.type in types and end - start < max_lines:
                found.append((start, end, _name(child)))
            elif child.child_count:
                stack.append(child)
    return sorted(found, key=lambda s: (s[0], s[1]))


def _name(node: Node) -> str | None:
    # Python wraps decorated functions and classes in a decorated_definition.
    node = node.child_by_field_name("definition") or node
    name = node.child_by_field_name("name")
    if name is None and node.named_child_count:
        # Go: type_declaration → type_spec → name
        name = node.named_children[0].child_by_field_name("name")
    return name.text.decode("utf-8", errors="replace") if name and name.text else None


def _windows(
    lines: list[str], start: int, end: int, limits: ChunkerLimits
) -> list[tuple[int, int]]:
    """Overlapping (start, end) windows over lines[start..end], blank edges trimmed."""
    while start <= end and not lines[start].strip():
        start += 1
    while end >= start and not lines[end].strip():
        end -= 1
    step = limits.max_lines - limits.overlap_lines
    windows = []
    for s in range(start, end + 1, step):
        windows.append((s, min(s + limits.max_lines - 1, end)))
        if windows[-1][1] == end:
            break
    return windows


def _chunk(
    path: str,
    lines: list[str],
    start: int,
    end: int,
    language: str | None,
    symbol: str | None = None,
) -> Chunk:
    text = "\n".join(lines[start : end + 1])
    return Chunk(path, start + 1, end + 1, text, language, symbol)


def _fit(chunk: Chunk, max_chars: int) -> list[Chunk]:
    """`chunk` as consecutive pieces of at most max_chars; a longer line is cut."""
    if len(chunk.text) <= max_chars:
        return [chunk]
    parts: list[Chunk] = []
    pieces: list[str] = []
    first = last = chunk.start_line
    for row, line in enumerate(chunk.text.split("\n"), start=chunk.start_line):
        for i in range(0, max(len(line), 1), max_chars):
            piece = line[i : i + max_chars]
            if pieces and sum(map(len, pieces)) + len(pieces) + len(piece) > max_chars:
                text = "\n".join(pieces)
                parts.append(replace(chunk, start_line=first, end_line=last, text=text))
                pieces, first = [], row
            pieces.append(piece)
            last = row
    text = "\n".join(pieces)
    parts.append(replace(chunk, start_line=first, end_line=last, text=text))
    return parts
