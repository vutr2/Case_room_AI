"""Vector helpers shared by the embedder and the store (a module of its own: no import cycle)."""

import numpy as np


def is_rejected(row: np.ndarray) -> bool:
    """True for the all-NaN row embed_documents returns for a passage the model refused to embed."""
    return bool(np.isnan(row).any())
