"""Exact advertised Host numeric domains; Owner retains business authority."""

from typing import Annotated

from pydantic import Field

HOST_WIRE_INT_MAX = (1 << 53) - 1
POSTGRES_BIGINT_MAX = (1 << 63) - 1

HostReadBigint = Annotated[int, Field(strict=True, ge=1, le=POSTGRES_BIGINT_MAX)]
HostNonnegativeInteger = Annotated[int, Field(strict=True, ge=0, le=HOST_WIRE_INT_MAX)]
HostPositiveRevision = Annotated[int, Field(strict=True, ge=1, le=HOST_WIRE_INT_MAX)]
HostAdvancableRevision = Annotated[int, Field(strict=True, ge=1, le=HOST_WIRE_INT_MAX - 1)]
