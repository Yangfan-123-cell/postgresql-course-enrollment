"""Add the week-two EXPLAIN comparison indexes."""

from alembic import op


revision = "0002_add_perf_indexes"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE INDEX IF NOT EXISTS idx_enrollments_section_status ON enrollments (section_id, status)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_sections_term_hot ON sections (term, enrolled_count DESC)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_courses_dept_archived ON courses (dept, archived)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_enrollments_student_status ON enrollments (student_id, status)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_enrollments_student_status")
    op.execute("DROP INDEX IF EXISTS idx_courses_dept_archived")
    op.execute("DROP INDEX IF EXISTS idx_sections_term_hot")
    op.execute("DROP INDEX IF EXISTS idx_enrollments_section_status")
