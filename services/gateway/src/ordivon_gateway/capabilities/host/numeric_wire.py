"""Stable public integer syntax; exact domain checks before Owner forwarding.

The legacy Gateway MCP ABI advertises integer syntax, not a promise that every
integer is a valid Host operation. Read selectors need not be persisted or
included in a JCS command receipt; their upper bound depends on the Owner
query. Do not coerce bool, float or text into an integer. Mutation operands
remain bounded to the existing exact Host V1 JCS domain.
"""

from typing import Annotated

from pydantic import AfterValidator, Field, StrictInt, TypeAdapter

HOST_WIRE_INT_MAX = (1 << 53) - 1
POSTGRES_BIGINT_MAX = (1 << 63) - 1

# Native strict integer syntax is the established public MCP ABI. Reuse the
# native Pydantic domain validators at the semantic boundary; the read horizon
# and persistence invariants remain owned by Host.
HostReadNonnegativeInteger = Annotated[
    StrictInt, AfterValidator(TypeAdapter(Annotated[int, Field(ge=0)]).validate_python)
]
HostReadPositiveBigint = Annotated[
    StrictInt,
    AfterValidator(
        TypeAdapter(Annotated[int, Field(ge=1, le=POSTGRES_BIGINT_MAX)]).validate_python
    ),
]
HostNonnegativeInteger = Annotated[
    StrictInt,
    AfterValidator(TypeAdapter(Annotated[int, Field(ge=0, le=HOST_WIRE_INT_MAX)]).validate_python),
]
HostPositiveRevision = HostReadPositiveBigint
HostAdvancableRevision = Annotated[
    StrictInt,
    AfterValidator(
        TypeAdapter(Annotated[int, Field(ge=1, le=HOST_WIRE_INT_MAX - 1)]).validate_python
    ),
]
