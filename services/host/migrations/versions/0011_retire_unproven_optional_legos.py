"""retire unproven optional Social Work LEGO

Revision ID: 0011
Revises: 0010

WorkRelation and CoordinationIntent were held off the northbound surface after real
dogfood produced zero records. A fresh production census before this migration again
observed both tables empty and no production consumer outside Host. This migration
fails closed if either table contains data; non-empty state requires a new explicit
adoption/migration decision rather than silent deletion.
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

_GUARD_AND_DROP = r"""
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM work_relations) THEN
        RAISE EXCEPTION '0011 refuses to drop non-empty work_relations';
    END IF;
    IF EXISTS (SELECT 1 FROM coordination_intents) THEN
        RAISE EXCEPTION '0011 refuses to drop non-empty coordination_intents';
    END IF;
END
$$;

DROP TABLE work_relations;
DROP TABLE coordination_intents;

ALTER TABLE host_v2_schema DROP CONSTRAINT IF EXISTS host_v2_schema_schema_version_check;
ALTER TABLE host_v2_schema ADD CONSTRAINT host_v2_schema_schema_version_check
    CHECK (schema_version BETWEEN 1 AND 11);
UPDATE host_v2_schema SET schema_version=11 WHERE singleton;
"""


def upgrade() -> None:
    op.execute(_GUARD_AND_DROP)


def downgrade() -> None:
    raise RuntimeError(
        "0011 is a destructive retirement boundary for unproven optional LEGO; "
        "reintroduce WorkRelation or CoordinationIntent only from a new workload-backed design"
    )
