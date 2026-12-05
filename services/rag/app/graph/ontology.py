"""The ontology: which entity and relation types the system accepts (Handout 2, Bài 12).

Keep it small: fewer types make the LLM extract more consistently, and you can evaluate it.

Entity types and examples (synthetic):
    CONDITION   ung thư vú xâm nhập, đái tháo đường type 2
    MEDICATION  trastuzumab, metformin
    PROCEDURE   sinh thiết lõi kim, phẫu thuật bảo tồn
    BIOMARKER   HER2, ER, Ki-67
    LAB_TEST    HbA1c, creatinine

Relation types (direction, meaning):
    TREATS                MEDICATION -> CONDITION                 the drug is used for the disease
    MARKER_OF             BIOMARKER -> CONDITION                  the marker goes with the disease
    DIAGNOSED_BY          CONDITION -> PROCEDURE or LAB_TEST      the disease is established by it
    CONTRAINDICATED_WITH  MEDICATION -> CONDITION                 the drug must not be used with it

Every entity mention carries `negated` ("không có di căn" -> negated=True) and `value`
("HER2 3+" -> name "HER2", value "3+").

Field(description=...) is not only documentation: LangChain puts it in the JSON schema sent
to the LLM, so each description is part of the prompt. They are written for the model.
"""

from __future__ import annotations

from typing import Literal, get_args

from pydantic import BaseModel, Field

EntityType = Literal["CONDITION", "MEDICATION", "PROCEDURE", "BIOMARKER", "LAB_TEST"]
RelationType = Literal["TREATS", "MARKER_OF", "DIAGNOSED_BY", "CONTRAINDICATED_WITH"]

# Read from the Literal types, so the prompt and the checks never keep a second copy of the list.
ENTITY_TYPES: tuple[EntityType, ...] = get_args(EntityType)
RELATION_TYPES: tuple[RelationType, ...] = get_args(RelationType)

# For each relation: the entity types allowed at the source end, and at the target end.
ALLOWED_PAIRS: dict[RelationType, tuple[set[EntityType], set[EntityType]]] = {
    "TREATS": ({"MEDICATION"}, {"CONDITION"}),
    "MARKER_OF": ({"BIOMARKER"}, {"CONDITION"}),
    "DIAGNOSED_BY": ({"CONDITION"}, {"PROCEDURE", "LAB_TEST"}),
    "CONTRAINDICATED_WITH": ({"MEDICATION"}, {"CONDITION"}),
}


class Entity(BaseModel):
    """One mention of a medical entity in a chunk."""

    name: str = Field(
        description=(
            "The entity name exactly as written in the text, without its measured value or result: "
            'write "HER2" for "HER2 3+", "Ki-67" for "Ki-67: 45%".'
        )
    )
    type: EntityType = Field(description="The entity type; only these types exist: " + ", ".join(ENTITY_TYPES) + ".")
    value: str | None = Field(
        default=None,
        description=(
            'The value or result written next to the entity, if any, such as "3+", "45%", "dương tính", '
            '"negative", "7.2%". Null when the text gives none.'
        ),
    )
    negated: bool = Field(
        default=False,
        description=(
            "True when the text says the entity is absent, ruled out or not given: "
            '"không có di căn", "no metastasis", "chưa dùng trastuzumab". False otherwise.'
        ),
    )
    evidence: str = Field(
        description=(
            "A short quote copied character for character from the text that shows this mention "
            "(a few words). Never paraphrase or translate it."
        )
    )


class Relation(BaseModel):
    """A relation stated in the text between two entities of the same extraction."""

    source: str = Field(description="The `name` of the entity at the source end, as given in `entities`.")
    target: str = Field(description="The `name` of the entity at the target end, as given in `entities`.")
    type: RelationType = Field(
        description=(
            "TREATS (MEDICATION -> CONDITION), MARKER_OF (BIOMARKER -> CONDITION), "
            "DIAGNOSED_BY (CONDITION -> PROCEDURE or LAB_TEST), "
            "CONTRAINDICATED_WITH (MEDICATION -> CONDITION)."
        )
    )
    evidence: str = Field(
        description="A short quote copied character for character from the text that states the relation."
    )


class Extraction(BaseModel):
    """Everything extracted from one chunk; both lists are empty when the chunk has nothing medical."""

    entities: list[Entity] = Field(default_factory=list, description="Every entity mention in the text.")
    relations: list[Relation] = Field(
        default_factory=list, description="Only relations the text states explicitly; never inferred ones."
    )
