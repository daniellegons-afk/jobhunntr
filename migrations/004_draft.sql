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
