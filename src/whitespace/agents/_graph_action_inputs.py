"""The graph tools as a model sees them, and the check of what it sends back."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, ValidationError, model_validator

QUERY_CHARS = 512

ENTITY_LIMIT = 10
FACT_LIMIT = 12
INSPECT_LIMIT = 24
SOURCE_LIMIT = 8


class InvalidAction(Exception):
    """The model's call cannot be run; the text tells the model what to correct."""


def _usable(text: str) -> str:
    if len(text) > QUERY_CHARS:
        raise ValueError("too long")
    if not any(character.isalnum() for character in text):
        raise ValueError("no words")
    return " ".join(text.split())


Text = Annotated[str, AfterValidator(_usable)]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Search(_Input):
    query: Text
    center: Text | None = None


class Words(_Input):
    query: Text


class Inspect(_Input):
    entity: Text | None = None
    entity_name: Text | None = None

    @model_validator(mode="after")
    def _one(self) -> Inspect:
        if (self.entity is None) == (self.entity_name is None):
            raise ValueError("give one of the two")
        return self


class Read(_Input):
    source: Text


class Describe(_Input):
    community: Text


INPUTS: dict[str, type[_Input]] = {
    "search_graph": Search,
    "list_entities": Search,
    "inspect_entity": Inspect,
    "search_episodes": Words,
    "read_episode": Read,
    "search_communities": Words,
    "describe_community": Describe,
}
COMMUNITY_TOOLS = frozenset({"search_communities", "describe_community"})


def parse(name: str, arguments: Any) -> _Input:
    """The checked input of tool ``name``, or ``InvalidAction`` before anything is read."""
    model = INPUTS.get(name)
    if model is None:
        raise InvalidAction("There is no tool with that name.")
    if not isinstance(arguments, dict):
        raise InvalidAction("The arguments must be one JSON object.")
    try:
        return model.model_validate(arguments)
    except ValidationError as error:
        fields = dict.fromkeys(str(item["loc"][0]) for item in error.errors() if item["loc"])
        known = [field for field in fields if field in model.model_fields]
        if len(known) < len(fields):
            raise InvalidAction(f"This tool takes only: {', '.join(model.model_fields)}.") from None
        if not known:
            raise InvalidAction(f"Give exactly one of: {', '.join(model.model_fields)}.") from None
        raise InvalidAction(
            f"Correct {', '.join(known)}: text with a word or number in it, at most "
            f"{QUERY_CHARS} characters."
        ) from None


def _tool(name: str, description: str, required: tuple[str, ...], **texts: str) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": {
                field: {"type": "string", "description": text} for field, text in texts.items()
            },
            "required": list(required),
            "additionalProperties": False,
        },
    }


_QUERY = "What to look for, in your own words."
_CENTER = (
    "Optional: the handle of an entity from an earlier result. Matches at that entity come "
    "first, then matches one fact away, then the rest."
)

DEFINITIONS: tuple[dict[str, Any], ...] = (
    _tool(
        "search_graph",
        f"Search the facts of the knowledge graph by meaning and by words. Returns up to "
        f"{FACT_LIMIT} directed facts (entity -> entity), each with its key, dates, entity "
        "handles and source handles.",
        ("query",),
        query=_QUERY,
        center=_CENTER,
    ),
    _tool(
        "list_entities",
        f"Find entities by name or topic. Returns up to {ENTITY_LIMIT} entities, each with a "
        "handle and a short summary. The summaries are written by a model and are not evidence.",
        ("query",),
        query=_QUERY,
        center=_CENTER,
    ),
    _tool(
        "inspect_entity",
        f"Read the facts at one entity, newest first, at most {INSPECT_LIMIT}, so this may not "
        "be everything. Give its handle, or a name: a name picks the one entity with the "
        "shortest name that contains it.",
        (),
        entity="The handle of an entity from an earlier result. Preferred.",
        entity_name="A name, only when you have no handle.",
    ),
    _tool(
        "search_episodes",
        f"Search the original documents by their words, also where no fact was extracted. "
        f"Returns up to {SOURCE_LIMIT} sources, each with a handle, a name, a date and the "
        "start of its text.",
        ("query",),
        query="Words that the document itself would use.",
    ),
    _tool(
        "read_episode",
        "Read one original document from its start, up to a length limit.",
        ("source",),
        source="The handle of a source from an earlier result.",
    ),
    _tool(
        "search_communities",
        "Find clusters of related entities. Returns up to five clusters, each with a handle, "
        "a plain label, some member entities and facts to follow.",
        ("query",),
        query=_QUERY,
    ),
    _tool(
        "describe_community",
        "Ask for a short explanation of what connects the members of one cluster. Use it only "
        "when that is unclear. The explanation is a lead, not evidence.",
        ("community",),
        community="The handle of a cluster from an earlier search_communities result.",
    ),
)
