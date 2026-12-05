"""Tests for the student extractor (Handout 4, Bài 28): a fake OpenAI-compatible server, no model.

Also the training command: built from the TOML config, one argument per list item.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.graph.extract import SYSTEM_PROMPT, build_extractor
from app.graph.local_extractor import LocalExtractionError, build_local_extractor, parse_extraction
from distill.train import ROOT, build_lora_command, load_config

GOOD = json.dumps(
    {
        "entities": [{"name": "HER2", "type": "BIOMARKER", "value": "3+", "negated": False, "evidence": "HER2 3+"}],
        "relations": [],
    }
)
ITEM = {"title": "[Synthetic] Pathology", "text": "HER2 3+ by IHC."}


class FakeServer:
    """Answers /chat/completions with the next scripted reply and records every request body."""

    def __init__(self, replies: list[str]) -> None:
        """`replies` in order; the last one is repeated when the script runs out."""
        self.replies = replies
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """One chat completion in the OpenAI response format."""
        body = json.loads(request.content)
        self.requests.append(body)
        content = self.replies[min(len(self.requests), len(self.replies)) - 1]
        return httpx.Response(
            200,
            json={
                "id": f"cmpl-{len(self.requests)}",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
        )


def extractor(server: FakeServer, max_retries: int = 1) -> Any:
    """A local extractor whose HTTP calls go to `server`."""
    return build_local_extractor(
        "http://student.test/v1",
        "extractor-v1",
        max_retries,
        http_client=httpx.Client(transport=httpx.MockTransport(server)),
    )


def test_valid_answer_is_one_call_with_the_training_prompts() -> None:
    server = FakeServer([GOOD])
    result = extractor(server).invoke(ITEM)
    assert [e.name for e in result.entities] == ["HER2"]
    assert len(server.requests) == 1
    messages = server.requests[0]["messages"]
    assert messages[0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert messages[1]["content"] == "Document title: [Synthetic] Pathology\n\nPassage:\nHER2 3+ by IHC."
    assert server.requests[0]["model"] == "extractor-v1" and server.requests[0]["temperature"] == 0


def test_broken_then_valid_answer_retries_once_with_the_error() -> None:
    server = FakeServer(['{"entities": [{"name": "X", "type": "ORGAN"', GOOD])
    result = extractor(server).invoke(ITEM)
    assert len(result.entities) == 1
    assert len(server.requests) == 2
    retry = server.requests[1]["messages"]
    assert retry[2]["role"] == "assistant"
    assert retry[3]["role"] == "user" and "not a valid extraction" in retry[3]["content"]


def test_always_broken_raises_after_one_plus_max_retries() -> None:
    server = FakeServer(['{"entities": [{"name": "X", "type": "ORGAN", "evidence": "x"}]}'])
    with pytest.raises(LocalExtractionError, match="after 3 attempts"):
        extractor(server, max_retries=2).invoke(ITEM)
    assert len(server.requests) == 3


def test_parse_extraction_accepts_a_fenced_answer_and_rejects_text() -> None:
    assert parse_extraction(f"```json\n{GOOD}\n```").entities[0].value == "3+"
    with pytest.raises(ValueError):
        parse_extraction("HER2 is positive.")


def test_build_extractor_routes_the_local_prefix() -> None:
    runnable = build_extractor("local:extractor-v1", base_url="http://student.test/v1", max_retries=0)
    assert runnable.__class__.__name__ == "RunnableLambda"


def test_lora_command_from_the_config_file() -> None:
    cfg = load_config(ROOT / "distill" / "configs" / "extractor-v1.toml")
    command = build_lora_command(cfg)
    assert command[1:4] == ["-m", "mlx_lm", "lora"]
    assert all(" " not in argument for argument in command[1:])
    assert command[command.index("--model") + 1] == cfg.base_model
    assert command[command.index("--iters") + 1] == str(cfg.iters)
    assert "--mask-prompt" in command and "--train" in command
    assert Path(command[command.index("--adapter-path") + 1]).is_absolute()
