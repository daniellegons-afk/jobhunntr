-- JobHuntr schema (PostgreSQL), draft v1
-- Multi-user. The agent prepares applications and stops at READY_FOR_REVIEW;
-- only the user can move an application to SUBMITTED.

CREATE TABLE app_user (
    user_id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email          TEXT NOT NULL UNIQUE,
    password_hash  TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Constraints the agent uses to filter jobs (one row per user).
CREATE TABLE user_preference (
    user_id          BIGINT PRIMARY KEY REFERENCES app_user(user_id) ON DELETE CASCADE,
    locations        TEXT[]  NOT NULL DEFAULT '{}',
    work_types       TEXT[]  NOT NULL DEFAULT '{}',   -- e.g. {'remote','hybrid','on-site'}
    min_salary       INTEGER,
    needs_sponsorship BOOLEAN,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE resume (
    resume_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      BIGINT NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
    kind         TEXT NOT NULL CHECK (kind IN ('generalized','tailored')),
    file_type    TEXT NOT NULL CHECK (file_type IN ('pdf','docx','txt')),
    storage_key  TEXT NOT NULL,                       -- e.g. S3 object key, not the file itself
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE employer (
    employer_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE
);

-- A role at a company. Many postings can point at one job (reposts).
CREATE TABLE job (
    job_id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    employer_id  BIGINT NOT NULL REFERENCES employer(employer_id),
    title        TEXT NOT NULL,
    location     TEXT,
    work_type    TEXT CHECK (work_type IN ('remote','hybrid','on-site')),
    UNIQUE (employer_id, title, location)
);

-- One appearance of a job on a source. Each repost is a new row.
CREATE TABLE posting (
    posting_id   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id       BIGINT NOT NULL REFERENCES job(job_id),
    source       TEXT NOT NULL,                       -- e.g. 'simplify-github'
    url          TEXT NOT NULL UNIQUE,
    date_posted  DATE,
    first_seen   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_checked TIMESTAMPTZ,
    status       TEXT NOT NULL DEFAULT 'live' CHECK (status IN ('live','closed','unknown')),
    requires_citizenship BOOLEAN,                     -- extracted by the checker agent
    sponsorship  TEXT,                                -- as stated by the source
    degrees      TEXT[] NOT NULL DEFAULT '{}',        -- degrees the listing accepts
    verified_location  TEXT,                          -- from the posting page itself
    verified_work_type TEXT CHECK (verified_work_type IN ('remote','hybrid','on-site')),
    checked_by   TEXT,                                -- 'dryrun' or a model name
    check_notes  TEXT,
    verified     BOOLEAN NOT NULL DEFAULT false      -- true only if a page or API was actually read
);

CREATE TABLE application (
    application_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
    posting_id      BIGINT NOT NULL REFERENCES posting(posting_id),
    resume_id       BIGINT REFERENCES resume(resume_id),
    status          TEXT NOT NULL DEFAULT 'drafting'
                    CHECK (status IN ('drafting','ready_for_review','submitted',
                                      'responded','rejected','offer','withdrawn')),
    fit_score       NUMERIC(5,2),
    fit_reasons     TEXT,
    prepared_at     TIMESTAMPTZ,
    submitted_at    TIMESTAMPTZ,                      -- set only by the user's approval
    follow_up_date  DATE,
    UNIQUE (user_id, posting_id),
    -- Human-approval rule: a submitted timestamp needs a submitted-or-later status.
    CHECK (submitted_at IS NULL OR status NOT IN ('drafting','ready_for_review'))
);

CREATE TABLE response (
    response_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    application_id  BIGINT NOT NULL REFERENCES application(application_id) ON DELETE CASCADE,
    kind            TEXT NOT NULL
                    CHECK (kind IN ('follow_up','assessment','interview','offer','rejection')),
    received_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    source          TEXT NOT NULL CHECK (source IN ('manual','email')),
    note            TEXT
);

CREATE INDEX idx_application_user   ON application(user_id, status);
CREATE INDEX idx_posting_job        ON posting(job_id);
CREATE INDEX idx_response_app       ON response(application_id);

-- Metrics page examples
-- Applications submitted per user:
--   SELECT user_id, count(*) FROM application WHERE submitted_at IS NOT NULL GROUP BY user_id;
-- Funnel for one user:
--   SELECT status, count(*) FROM application WHERE user_id = $1 GROUP BY status;
-- Times a user applied to the same employer:
--   SELECT e.name, count(*) FROM application a
--   JOIN posting p USING (posting_id) JOIN job j USING (job_id) JOIN employer e USING (employer_id)
--   WHERE a.user_id = $1 AND a.submitted_at IS NOT NULL GROUP BY e.name;

-- (migration 004) standing answers and per-application drafts
-- Standing answers per user (address, phone, ...) and one draft per application.
CREATE TABLE IF NOT EXISTS user_answer (
    user_id  BIGINT NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
    key      TEXT   NOT NULL,
    value    TEXT   NOT NULL,
    PRIMARY KEY (user_id, key)
);

CREATE TABLE IF NOT EXISTS draft (
    draft_id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    application_id  BIGINT NOT NULL UNIQUE REFERENCES application(application_id) ON DELETE CASCADE,
    answers         JSONB  NOT NULL DEFAULT '{}',   -- field name -> answer text
    cover_note      TEXT   NOT NULL DEFAULT '',
    missing         TEXT[] NOT NULL DEFAULT '{}',   -- answers still needed from the user
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
