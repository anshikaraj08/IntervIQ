import pytest
from pydantic import ValidationError

from agents.rag.chunking.chunker import chunk_file, chunk_source
from agents.rag.config import ChunkerLimits, load_rag_config

LIMITS = ChunkerLimits(max_lines=10, overlap_lines=2, max_chars=1000)


def _spans(chunks):
    return [(c.symbol, c.start_line, c.end_line) for c in chunks]


def test_python_symbols_with_line_numbers():
    src = (
        b"import os\n\n"
        b"@cache\ndef add(a, b):\n    return a + b\n\n"
        b"class Dog:\n    def bark(self):\n        return 1\n"
    )
    chunks = chunk_source("app.py", src, LIMITS)
    assert _spans(chunks) == [(None, 1, 1), ("add", 3, 5), ("Dog", 7, 9)]
    assert chunks[1].text.startswith("@cache\ndef add")
    assert {c.language for c in chunks} == {"python"}


def test_long_symbol_is_opened_up_to_its_methods():
    body = "".join(f"        x = {i}\n" for i in range(5))
    src = f"class Big:\n    def a(self):\n{body}    def b(self):\n{body}".encode()
    chunks = chunk_source("big.py", src, LIMITS)
    assert _spans(chunks) == [(None, 1, 1), ("a", 2, 7), ("b", 8, 13)]


def test_long_symbol_without_inner_symbols_becomes_windows():
    src = ("def huge():\n" + "".join(f"    x = {i}\n" for i in range(20))).encode()
    chunks = chunk_source("huge.py", src, LIMITS)
    assert _spans(chunks) == [(None, 1, 10), (None, 9, 18), (None, 17, 21)]


def test_unparsed_file_becomes_overlapping_windows():
    src = "\n".join(f"line {i}" for i in range(1, 16)).encode()
    chunks = chunk_source("README.md", src, LIMITS)
    assert _spans(chunks) == [(None, 1, 10), (None, 9, 15)]
    assert chunks[0].language is None


def test_top_level_code_outside_symbols_is_kept():
    src = (
        b"const app = express();\napp.get('/', handler);\n\n"
        b"function handler(req, res) {\n  res.send('ok');\n}\n"
    )
    chunks = chunk_source("server.js", src, LIMITS)
    assert _spans(chunks) == [(None, 1, 2), ("handler", 4, 6)]


@pytest.mark.parametrize(
    ("path", "src", "names"),
    [
        (
            "a.ts",
            b"export function f(): void {}\ninterface Shape { x: number }\n",
            ["f", "Shape"],
        ),
        ("a.tsx", b"export class View {\n  render() { return <div/>; }\n}\n", ["View"]),
        (
            "a.go",
            b"package main\n\ntype T struct{}\n\nfunc (t T) Run() {}\n",
            ["T", "Run"],
        ),
        ("A.java", b"class A {\n  A() {}\n  void run() {}\n}\n", ["A"]),
    ],
)
def test_other_languages(path, src, names):
    chunks = chunk_source(path, src, LIMITS)
    assert [c.symbol for c in chunks if c.symbol] == names


def test_blank_file_has_no_chunks():
    assert chunk_source("empty.py", b"\n\n   \n", LIMITS) == []


def test_crlf_line_endings_keep_line_numbers():
    chunks = chunk_source("app.py", b"x = 1\r\n\r\ndef f():\r\n    pass\r\n", LIMITS)
    assert _spans(chunks) == [(None, 1, 1), ("f", 3, 4)]
    assert "\r" not in chunks[1].text


def test_chunk_file_reads_relative_path(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_bytes(b"def f():\n    pass\n")
    [chunk] = chunk_file(
        tmp_path, tmp_path.joinpath("src", "m.py").relative_to(tmp_path), LIMITS
    )
    assert (chunk.path, chunk.symbol) == ("src/m.py", "f")


def test_overlap_must_be_below_max_lines():
    with pytest.raises(ValidationError):
        ChunkerLimits(max_lines=5, overlap_lines=5, max_chars=1000)


def test_rag_yaml_has_chunker_limits():
    assert load_rag_config().chunker.max_lines > load_rag_config().chunker.overlap_lines


def test_long_lines_are_split_to_max_chars_without_losing_text():
    limits = ChunkerLimits(max_lines=10, overlap_lines=2, max_chars=50)
    rows = ["| " + "x" * 30, "| " + "y" * 30, "z" * 120, "end"]
    chunks = chunk_source("docs/table.md", "\n".join(rows).encode(), limits)
    assert all(len(c.text) <= 50 for c in chunks)
    assert "".join(c.text.replace("\n", "") for c in chunks) == "".join(rows)
    assert [(c.start_line, c.end_line) for c in chunks] == [
        (1, 1),
        (2, 2),
        (3, 3),
        (3, 3),
        (3, 4),
    ]
