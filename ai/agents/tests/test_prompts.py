import pytest
from pydantic import ValidationError

from agents.platform.prompts import LEVELS, Prompts, load_rubric

# The placeholders each shipped template must have; the agents fill these in.
EXPECTED = {
    "planner_system": set(),
    "planner_user": {"difficulty", "style", "areas", "max_topics", "profile", "code"},
    "interviewer_system": set(),
    "interviewer_user": {
        "difficulty",
        "style",
        "topic",
        "expected_points",
        "code",
        "summary",
        "recent_turns",
        "follow_ups_left",
        "questions_left",
        "answer",
    },
    "evaluator_system": set(),
    "evaluator_user": {
        "difficulty",
        "rubric",
        "topic",
        "expected_points",
        "code",
        "exchange",
    },
    "summarizer_system": set(),
    "summarizer_user": {"summary", "topic", "exchange"},
    "report_system": set(),
    "report_user": {
        "difficulty",
        "scores",
        "topics",
        "max_strengths",
        "max_suggestions",
    },
    "judge_system": set(),
    "judge_user": {"difficulty", "style", "topic", "code", "answer", "question"},
}


def test_shipped_prompts_have_expected_placeholders():
    prompts = Prompts()
    for name, fields in EXPECTED.items():
        assert prompts.fields(name) == fields, name


def test_system_prompts_are_fixed_text():
    # Identical every turn, so the prompt prefix can be cached.
    prompts = Prompts()
    for name in EXPECTED:
        if name.endswith("_system"):
            assert prompts.render(name)


def test_render_leaves_braces_in_values_alone(tmp_path):
    (tmp_path / "p.md").write_text("code:\n{code}\n", encoding="utf-8")
    text = Prompts(tmp_path).render("p", code="def f(): return {x}.{y}")
    assert text == "code:\ndef f(): return {x}.{y}"


def test_render_rejects_missing_and_extra_values(tmp_path):
    (tmp_path / "p.md").write_text("{a} {b}", encoding="utf-8")
    prompts = Prompts(tmp_path)
    with pytest.raises(KeyError, match="missing"):
        prompts.render("p", a=1)
    with pytest.raises(KeyError, match="unexpected"):
        prompts.render("p", a=1, b=2, c=3)
    with pytest.raises(KeyError, match="unknown prompt"):
        prompts.render("nope")


@pytest.mark.parametrize("bad", ["{a.b}", "{a[0]}", "{}"])
def test_load_rejects_non_name_placeholders(tmp_path, bad):
    (tmp_path / "p.md").write_text(f"x {bad}", encoding="utf-8")
    with pytest.raises(ValueError, match="bad placeholders"):
        Prompts(tmp_path)


def test_load_rejects_empty_folder(tmp_path):
    with pytest.raises(ValueError, match="no prompt templates"):
        Prompts(tmp_path)


def test_env_var_overrides_prompts_dir(tmp_path, monkeypatch):
    (tmp_path / "only.md").write_text("hi", encoding="utf-8")
    monkeypatch.setenv("AGENTS_PROMPTS_DIR", str(tmp_path))
    assert Prompts().render("only") == "hi"


def test_shipped_rubric():
    rubric = load_rubric()
    assert rubric.version
    assert list(rubric.dimensions) == [
        "correctness",
        "depth",
        "code_grounding",
        "communication",
    ]
    for level in LEVELS:
        text = rubric.for_level(level)
        assert text.count("\n") == 3
        assert rubric.dimensions["depth"].levels[level] in text


def test_rubric_needs_every_level(tmp_path):
    path = tmp_path / "r.yaml"
    path.write_text(
        'version: "1"\n'
        "dimensions:\n"
        "  depth:\n"
        "    description: d\n"
        "    levels: {junior: j, mid: m}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="missing levels"):
        load_rubric(path)


def test_rubric_rejects_unknown_level(tmp_path):
    path = tmp_path / "r.yaml"
    path.write_text(
        'version: "1"\n'
        "dimensions:\n"
        "  depth:\n"
        "    description: d\n"
        "    levels: {junior: j, mid: m, senior: s, staff: x}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_rubric(path)
