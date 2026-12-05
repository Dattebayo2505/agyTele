"""Tests for the agent-skill suppression gate."""
from __future__ import annotations

import pytest

from src.core.skills_gate import SKILLS_OFF_DIRECTIVE, gate_prompt, wants_skills


@pytest.mark.parametrize(
    "text",
    [
        "What's up?",
        "fix the bug in parser.py",
        "do some brainstorming please",
        "let us brainstorm ideas",
        "",
        "deploy to prod",
        "we need tdd\nfor this module",
        "brainstorming\nnotes",
    ],
)
def test_ordinary_messages_do_not_opt_in(text: str) -> None:
    assert wants_skills(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "use the brainstorming skill",
        "run superpowers on this",
        "skills on",
        "/brainstorming",
        "use systematic-debugging",
        "apply test-driven-development here",
        "What skill should I use?",
        "please\n/brainstorming",
        "please\r\n/brainstorming",
        "first line\n(/systematic-debugging)",
        "run /tdd on this",
        "use diagnosing-bugs",
    ],
)
def test_explicit_requests_opt_in(text: str) -> None:
    assert wants_skills(text) is True


def test_gate_prefixes_directive_by_default() -> None:
    out = gate_prompt("What's up?", "What's up?")
    assert out.startswith(SKILLS_OFF_DIRECTIVE)
    assert out.endswith("What's up?")


def test_gate_passes_through_when_user_opts_in() -> None:
    prompt = "use the brainstorming skill to plan this"
    assert gate_prompt(prompt, prompt) == prompt


def test_gate_uses_user_text_not_augmented_prompt() -> None:
    """Media prompts wrap the user's text; the decision must follow the user."""
    augmented = "[photo attached: diagram.png]\nuse the brainstorming skill"
    assert gate_prompt(augmented, "use the brainstorming skill") == augmented
    assert gate_prompt(augmented, "what is this").startswith(SKILLS_OFF_DIRECTIVE)
