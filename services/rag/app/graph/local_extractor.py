"""The student extractor: a small fine-tuned model behind a local OpenAI-compatible server (Handout 4, Bài 28).

    uv run --group distill mlx_lm.server --model <base> --adapter-path distill/adapters/extractor-v1 --port 8080
    EXTRACTION_MODEL=local:<model name> LOCAL_LLM_URL=http://127.0.0.1:8080/v1

The student is called with EXACTLY the prompts it was trained on (SYSTEM_PROMPT and USER_PROMPT of
extract.py, the same as distill/dataset.py writes). Structured output is not requested: not every
local server supports a JSON schema, so the answer is parsed and validated with Pydantic here, and a
broken answer is retried with a short error message. The result is a Runnable of the same type as the
teacher's extractor, so extract_chunks (cache, validation, per-chunk errors) does not change.
"""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_openai import ChatOpenAI
from pydantic import SecretStr, ValidationError

from .extract import SYSTEM_PROMPT, USER_PROMPT, ExtractInput
from .ontology import Extraction

DEFAULT_LOCAL_LLM_URL = "http://127.0.0.1:8080/v1"

# A model may wrap its JSON in a ```json fence even when trained not to.
_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


class LocalExtractionError(ValueError):
    """The student's answer was not a valid Extraction after every retry."""


def parse_extraction(text: str) -> Extraction:
    """Parse the model's answer as an Extraction: a fence is removed, then JSON and schema are checked.

    Raises json.JSONDecodeError or pydantic.ValidationError (both ValueError) on a broken answer.
    """
    match = _FENCE.match(text)
    body = match.group(1) if match else text.strip()
    return Extraction.model_validate(json.loads(body))


def _short_error(error: ValueError) -> str:
    """One line describing a parse or validation error, for the retry message."""
    if isinstance(error, ValidationError):
        first = error.errors()[0]
        return f"{'.'.join(str(part) for part in first['loc'])}: {first['msg']}"
    return str(error).splitlines()[0][:200]


def build_local_extractor(
    base_url: str,
    model: str,
    max_retries: int = 1,
    *,
    timeout: float | None = None,
    http_client: httpx.Client | None = None,
) -> Runnable[ExtractInput, Extraction]:
    """A Runnable {"title", "text"} -> Extraction over a local OpenAI-compatible server.

    One call, then at most `max_retries` more when the answer does not parse: each retry adds the
    broken answer and a one-line error to the conversation. After 1 + max_retries failures it raises
    LocalExtractionError; extract_chunks then logs and skips that chunk. ChatOpenAI's own retries are
    off (max_retries=0): a server error is not a broken answer. `http_client` lets tests use a fake server.
    """
    options: dict[str, Any] = {}
    if timeout is not None:
        options["timeout"] = timeout
    if http_client is not None:
        options["http_client"] = http_client
    chat = ChatOpenAI(
        base_url=base_url, api_key=SecretStr("local"), model=model, temperature=0, max_retries=0, **options
    )

    def extract(item: ExtractInput) -> Extraction:
        """Ask, parse, and retry with the error until the answer is a valid Extraction."""
        messages: list[BaseMessage] = [
            SystemMessage(SYSTEM_PROMPT),
            HumanMessage(USER_PROMPT.format(title=item["title"], text=item["text"])),
        ]
        last_error = ""
        for _ in range(1 + max_retries):
            answer = chat.invoke(messages)
            text = answer.content if isinstance(answer.content, str) else json.dumps(answer.content)
            try:
                return parse_extraction(text)
            except ValueError as error:
                last_error = _short_error(error)
                messages += [
                    AIMessage(text),
                    HumanMessage(
                        f"Your answer was not a valid extraction ({last_error}). "
                        "Answer again with only the JSON object."
                    ),
                ]
        raise LocalExtractionError(f"no valid extraction after {1 + max_retries} attempts: {last_error}")

    return RunnableLambda(extract)
