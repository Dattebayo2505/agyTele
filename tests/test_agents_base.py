"""Agent-neutral turn types in src.agents.base."""
import asyncio
import dataclasses

import pytest

from src.agents.base import TurnHooks, TurnRequest, TurnResult
from src.core.config import load_config


def test_turn_result_defaults_match_former_agyresult():
    # stderr never had a default on AgyResult, so it stays required.
    r = TurnResult(text="hi", exit_code=0, stderr="")
    assert (r.usage, r.error, r.finished_reason, r.denied_actions) == (None, "", "", ())


def test_turn_request_is_frozen(config_file):
    cfg = load_config(config_file)
    req = TurnRequest("p", "/d", False, "", "", "auto", "", "", cfg)
    with pytest.raises(dataclasses.FrozenInstanceError):
        req.prompt = "x"


def test_turn_hooks_defaults():
    h = TurnHooks(stop_event=asyncio.Event())
    assert h.on_event is None and h.on_permission is None
