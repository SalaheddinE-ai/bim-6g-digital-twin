"""Typed errors of the spatial engine (callers - e.g. the M08 agent - can react to each kind)."""


class SpatialError(Exception):
    """Base class."""


class GraphError(SpatialError):
    """Invalid graph construction (duplicate node, non-serialisable attribute, ...)."""


class InvalidRelationshipError(GraphError):
    """Unknown relation, endpoint kinds not allowed for it, or unknown provenance/direction."""


class ElementNotFoundError(SpatialError):
    """No node with this GlobalId / identifier."""


class NotARoomError(SpatialError):
    """The identifier exists but is not a space."""


class AmbiguousRoomError(SpatialError):
    """A room name/reference matches several spaces: the caller must disambiguate."""

    def __init__(self, query: str, candidates: list[dict]):
        super().__init__(f"'{query}' matches {len(candidates)} spaces; use a GlobalId")
        self.query = query
        self.candidates = candidates


class InvalidPositionError(SpatialError):
    """A position is not a finite 3-vector of metres."""
