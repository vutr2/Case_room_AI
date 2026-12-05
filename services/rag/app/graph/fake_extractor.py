"""A dictionary-based extractor for tests: fast, offline and deterministic (Handout 2, Bài 12).

It is a real LangChain Runnable with only invoke() written by hand: batch(), with its
max_concurrency and return_exceptions, is LangChain's own, exactly as for the real extractor,
so extract_chunks cannot tell them apart.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from typing import Any

from langchain_core.runnables import Runnable, RunnableConfig

from .extract import ExtractInput
from .ontology import Entity, EntityType, Extraction

# Names the fake recognizes, with their type. Longer names are matched first, so
# "ung thư vú" wins over a shorter overlapping name.
DEFAULT_DICTIONARY: dict[str, EntityType] = {
    "HER2": "BIOMARKER",
    "ER": "BIOMARKER",
    "PR": "BIOMARKER",
    "Ki-67": "BIOMARKER",
    "trastuzumab": "MEDICATION",
    "pertuzumab": "MEDICATION",
    "metformin": "MEDICATION",
    "ung thư vú": "CONDITION",
    "di căn hạch": "CONDITION",
    "suy tim": "CONDITION",
    "đái tháo đường type 2": "CONDITION",
    "breast cancer": "CONDITION",
    "metastasis": "CONDITION",
    "sinh thiết lõi kim": "PROCEDURE",
    "echocardiogram": "PROCEDURE",
    "HbA1c": "LAB_TEST",
    "creatinine": "LAB_TEST",
}

# Words that, among the few words just before a name, mark it as negated.
NEGATION_WORDS = {"không", "no", "chưa"}
# A value written right after a name: "HER2 3+", "Ki-67: 45%", "HER2: dương tính".
_VALUE = re.compile(r"[ \t]*[:(]?[ \t]*(\d+[ \t]*\+|\d+(?:[.,]\d+)?[ \t]*%|dương tính|âm tính|positive|negative)")
_WORD = re.compile(r"\S+")


class FakeExtractor(Runnable[ExtractInput, Extraction]):
    """Finds the dictionary names in the text and returns them as entities (no relations).

    - matching ignores case for names longer than 3 characters; short acronyms (ER, PR) must
      match exactly, so "er" inside an English word is not a hit;
    - negated=True when "không", "chưa" or "no" is among the 3 words before the name;
    - value is read from right after the name ("3+", "45%", "dương tính");
    - evidence is the name with up to 3 words on each side, copied from the text, so it always
      passes validate_extraction's evidence check;
    - `calls` counts invoke() calls (thread-safe: batch runs them in parallel);
    - a text containing one of `fail_on` raises RuntimeError, to test partial batch failures.
    """

    def __init__(self, dictionary: dict[str, EntityType] | None = None, fail_on: Iterable[str] = ()) -> None:
        """Keep the dictionary (DEFAULT_DICTIONARY if None), the failure markers, a call counter, one regex per name."""
        self.dictionary = dict(DEFAULT_DICTIONARY if dictionary is None else dictionary)
        self.fail_on = list(fail_on)
        self.calls = 0
        self._calls_lock = threading.Lock()
        self._patterns = [
            (name, kind, re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", 0 if len(name) <= 3 else re.IGNORECASE))
            for name, kind in sorted(self.dictionary.items(), key=lambda item: -len(item[0]))
        ]

    def invoke(self, input: ExtractInput, config: RunnableConfig | None = None, **kwargs: Any) -> Extraction:
        """Extract the dictionary names found in input["text"]; raise if the text holds a fail_on marker."""
        with self._calls_lock:
            self.calls += 1
        text = input["text"]
        for marker in self.fail_on:
            if marker in text:
                raise RuntimeError(f"fake extractor failure on {marker!r}")

        words = list(_WORD.finditer(text))
        taken: list[tuple[int, int]] = []
        entities: list[Entity] = []
        for _, kind, pattern in self._patterns:
            for match in pattern.finditer(text):
                start, end = match.span()
                if any(start < t_end and t_start < end for t_start, t_end in taken):
                    continue  # inside a longer name already found
                taken.append((start, end))
                value = _VALUE.match(text, end)
                before = [w.group().casefold().strip(".,:;()") for w in words if w.end() <= start][-3:]
                entities.append(
                    Entity(
                        name=match.group(),
                        type=kind,
                        value=value.group(1) if value else None,
                        negated=any(word in NEGATION_WORDS for word in before),
                        evidence=self._window(text, words, start, end),
                    )
                )
        entities.sort(key=lambda entity: text.find(entity.evidence))
        return Extraction(entities=entities)

    @staticmethod
    def _window(text: str, words: list[re.Match[str]], start: int, end: int) -> str:
        """The name with up to 3 words on each side, as an exact slice of the text."""
        before = [w for w in words if w.end() <= start][-3:]
        after = [w for w in words if w.start() >= end][:3]
        lo = before[0].start() if before else start
        hi = after[-1].end() if after else end
        return text[lo:hi]
