import re
import unicodedata

STOPWORDS: frozenset[str] = frozenset(
    {
        # tiếng Anh
        "a",
        "an",
        "the",
        "of",
        "in",
        "on",
        "at",
        "to",
        "for",
        "from",
        "by",
        "with",
        "and",
        "or",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "as",
        "what",
        "which",
        "how",
        "does",
        "do",
        # tiếng Việt (âm tiết)
        "và",
        "của",
        "là",
        "có",
        "được",
        "cho",
        "các",
        "những",
        "một",
        "với",
        "trong",
        "này",
        "đó",
        "thì",
        "mà",
        "ở",
        "về",
        "đã",
        "đang",
        "sẽ",
        "gì",
        "nào",
    }
)

_WORD = re.compile(r"\w+(?:[+\-\u2212](?!\w))?")


# Characters a reader cannot see but a model reads (Handout 3, Bài 26): Unicode tag characters
# (U+E0000-U+E007F, an invisible copy of ASCII), zero-width characters and bidirectional controls
# (they can make stored text read differently from what is shown). Same list as stripInvisible in
# packages/ai/src/guards/input.ts.
_INVISIBLE = re.compile("[\U000e0000-\U000e007f\u200b-\u200d\u2060\ufeff\u202a-\u202e\u2066-\u2069]")


def strip_invisible(text: str) -> str:
    """Remove invisible tag, zero-width and bidi-control characters; everything else is kept."""
    return _INVISIBLE.sub("", text)


def normalize(text: str) -> str:
    """Passage to store: NFC, Go to next line using \n, Don't change any different content

    Invisible characters are removed (strip_invisible) BEFORE chunking, so chunk offsets point into
    the stored text and an instruction hidden in tag characters never reaches the index or a model.
    """
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return strip_invisible(text)


def tokenize(text: str, keep_stopwords: bool = False) -> list[str]:
    """Token to compare matching: normalize, casefold, get rid of stopword

    keep_stopwords=True keeps every token, for entity linking (Handout 2, Bài 13): an entity
    name may contain a stopword, and dropping it would break the n-grams of the name.
    """

    tokens = _WORD.findall(normalize(text).casefold())
    if keep_stopwords:
        return tokens

    return [t for t in tokens if t not in STOPWORDS]
