"""Create the baseline schema matching sql/01_schema.sql."""

from alembic import op


revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TYPE user_role AS ENUM ('student', 'admin')")
    op.execute("CREATE TYPE enrollment_state AS ENUM ('ACTIVE', 'DROPPED')")
    op.execute("CREATE TYPE waitlist_state AS ENUM ('WAITING', 'PROMOTED', 'CANCELLED')")
    op.execute("CREATE TYPE audit_action AS ENUM ('ENROLL', 'DROP', 'PROMOTE', 'DROP_WAITLIST')")

    op.execute("""
        CREATE TABLE users (
            id            BIGSERIAL PRIMARY KEY,
            student_no    VARCHAR(20)  NOT NULL,
            name          VARCHAR(50)  NOT NULL,
            password_hash VARCHAR(100) NOT NULL,
            role          user_role    NOT NULL DEFAULT 'student',
            major         VARCHAR(50)  NOT NULL DEFAULT '',
            created_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE UNIQUE INDEX uq_users_student_no ON users (student_no)")

    op.execute("""
        CREATE TABLE courses (
            id        BIGSERIAL PRIMARY KEY,
            code      VARCHAR(20)  NOT NULL,
            name      VARCHAR(100) NOT NULL,
            credits   SMALLINT     NOT NULL CHECK (credits BETWEEN 1 AND 10),
            dept      VARCHAR(50)  NOT NULL,
            archived  BOOLEAN      NOT NULL DEFAULT false,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE UNIQUE INDEX uq_courses_code ON courses (code)")

    op.execute("""
        CREATE TABLE sections (
            id             BIGSERIAL PRIMARY KEY,
            course_id      BIGINT      NOT NULL REFERENCES courses(id) ON DELETE RESTRICT,
            term           VARCHAR(20) NOT NULL,
            teacher        VARCHAR(50) NOT NULL,
            capacity       INT         NOT NULL CHECK (capacity >= 1),
            enrolled_count INT         NOT NULL DEFAULT 0,
            version        INT         NOT NULL DEFAULT 0,
            created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_sections_count_bounds
                CHECK (enrolled_count >= 0 AND enrolled_count <= capacity)
        )
    """)
    op.execute("CREATE UNIQUE INDEX uq_sections_course_term ON sections (course_id, term)")

    op.execute("""
        CREATE TABLE section_meetings (
            id           BIGSERIAL PRIMARY KEY,
            section_id   BIGINT NOT NULL REFERENCES sections(id) ON DELETE CASCADE,
            weekday      SMALLINT NOT NULL CHECK (weekday BETWEEN 1 AND 7),
            start_period SMALLINT NOT NULL CHECK (start_period BETWEEN 1 AND 12),
            end_period   SMALLINT NOT NULL CHECK (end_period BETWEEN 1 AND 12),
            CONSTRAINT ck_meeting_period_order CHECK (start_period <= end_period)
        )
    """)
    op.execute("CREATE INDEX idx_meetings_weekday ON section_meetings (weekday, start_period, end_period)")
    op.execute("CREATE INDEX idx_meetings_section ON section_meetings (section_id)")

    op.execute("""
        CREATE TABLE enrollments (
            id          BIGSERIAL PRIMARY KEY,
            student_id  BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            section_id  BIGINT NOT NULL REFERENCES sections(id) ON DELETE RESTRICT,
            status      enrollment_state NOT NULL DEFAULT 'ACTIVE',
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            dropped_at  TIMESTAMPTZ
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_enrollments_active
        ON enrollments (student_id, section_id)
        WHERE status = 'ACTIVE'
    """)

    op.execute("""
        CREATE TABLE waitlist_entries (
            id          BIGSERIAL PRIMARY KEY,
            student_id  BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            section_id  BIGINT NOT NULL REFERENCES sections(id) ON DELETE CASCADE,
            position    INT NOT NULL,
            status      waitlist_state NOT NULL DEFAULT 'WAITING',
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_waitlist_position UNIQUE (section_id, position)
        )
    """)
    op.execute("CREATE INDEX idx_waitlist_section_status ON waitlist_entries (section_id, status, position)")
    op.execute("""
        CREATE UNIQUE INDEX uq_waitlist_active
        ON waitlist_entries (student_id, section_id)
        WHERE status = 'WAITING'
    """)

    op.execute("""
        CREATE TABLE audit_log (
            id         BIGSERIAL PRIMARY KEY,
            actor_id   BIGINT NOT NULL,
            section_id BIGINT NOT NULL,
            action     audit_action NOT NULL,
            before     JSONB,
            after      JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX idx_audit_section_time ON audit_log (section_id, created_at)")

    op.execute("""
        CREATE TABLE system_config (
            key   VARCHAR(50) PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
    op.execute("INSERT INTO system_config (key, value) VALUES ('selection_open', 'false')")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS system_config")
    op.execute("DROP TABLE IF EXISTS audit_log")
    op.execute("DROP TABLE IF EXISTS waitlist_entries")
    op.execute("DROP TABLE IF EXISTS enrollments")
    op.execute("DROP TABLE IF EXISTS section_meetings")
    op.execute("DROP TABLE IF EXISTS sections")
    op.execute("DROP TABLE IF EXISTS courses")
    op.execute("DROP TABLE IF EXISTS users")
    op.execute("DROP TYPE IF EXISTS audit_action")
    op.execute("DROP TYPE IF EXISTS waitlist_state")
    op.execute("DROP TYPE IF EXISTS enrollment_state")
    op.execute("DROP TYPE IF EXISTS user_role")
