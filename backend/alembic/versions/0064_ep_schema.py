"""Create the ``ep`` schema: 16 tables, pgvector + FTS indexes, append-only logs.

Revision ID: 0064_ep_schema
Revises: 0063_weekly_voice_default

Implements ROADMAP §3.5 (canonical schema, ADR-007) and §7 T2.2, with ADR-014 for the
``user_id`` type (``integer``) and the foreign keys to the upstream ``users.id``.

``EP_DDL`` is a **frozen copy** of ``packages/contracts/sql/ep_schema.sql`` — the
generated canonical block — plus the objects the block delegates to this migration:

* the ``vector`` (pgvector) and ``pgcrypto`` extensions and the ``ep`` schema;
* the HNSW index on ``error_nodes.embedding`` and the GIN index on ``error_nodes.fts``
  (both are in the canonical block, kept here verbatim);
* the three append-only triggers (``spoken_review_logs``, ``word_review_logs``,
  ``word_game_answers``) required by the T2.2 acceptance criteria;
* the twelve ``user_id`` foreign keys to ``users(id)`` (ADR-014).

The copy is deliberate: a migration must keep applying what it applied the day it was
written.  ``backend/tests_ext/test_db.py`` fails when these statements and the canonical
block drift apart, which forces a **new** revision instead of a silent rewrite of history.

Append-only logs
----------------
``ep.ep_reject_mutation()`` raises ``restrict_violation`` on ``UPDATE`` *and* on
``DELETE``.  A single escape hatch exists for account deletion (a hard ``DELETE`` in
``users`` cannot cascade through these tables anyway, because the canonical internal
foreign keys are ``NO ACTION``): a transaction that explicitly runs
``SET LOCAL ep.append_only_maintenance = 'on'`` may delete rows, and still never update
them.  The purge routine itself is operational work (T9.2), not part of T2.2.

Downgrade
---------
``DROP SCHEMA ep CASCADE`` removes every object created here — tables, indexes,
constraints, triggers and the trigger function, which lives inside ``ep``.  The
``vector``/``pgcrypto`` extensions are **not** dropped: extensions are cluster-wide and
may predate this migration or be shared with other schemas, so dropping them would be a
destructive side effect.

Validation performed in this checkout (no PostgreSQL, no Docker):
the revision chain is read through Alembic's ``ScriptDirectory``; the migration is
rendered with ``alembic upgrade 0063:0064 --sql`` and the emitted SQL is compared with
``EP_DDL``; every canonical statement is compared with ``EP_DDL`` after whitespace
normalisation; and the ORM in ``app.ext.db.models`` is compared column by column with the
canonical block.  ``pg_dump --schema-only -n ep`` is compared by a test marked
``needs_postgres``, which was **not** executed on this machine.
"""

from __future__ import annotations

from alembic import op

revision = "0064_ep_schema"
down_revision = "0063_weekly_voice_default"
branch_labels = None
depends_on = None

EP_SCHEMA = "ep"
APPEND_ONLY_MAINTENANCE_GUC = "ep.append_only_maintenance"

#: Complete, self-contained statements applied by :func:`upgrade`.
EP_DDL: tuple[str, ...] = (
    """CREATE EXTENSION IF NOT EXISTS vector""",
    """CREATE EXTENSION IF NOT EXISTS pgcrypto""",
    """CREATE SCHEMA IF NOT EXISTS ep""",
    """CREATE TABLE ep.voice_sessions (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       integer NOT NULL,
  upstream_conversation_id text,
  kind          text NOT NULL CHECK (kind IN ('conversation','roleplay','four_three_two','review','drill','human_upload','episode')),
  engine        text NOT NULL DEFAULT 'cascade' CHECK (engine IN ('cascade','realtime','text','none')),
  persona       text,
  scenario      text,
  started_at    timestamptz NOT NULL DEFAULT now(),
  ended_at      timestamptz,
  audit_status  text NOT NULL DEFAULT 'pending' CHECK (audit_status IN ('pending','partial','complete','timeout'))
)""",
    """CREATE TABLE ep.utterances (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session_id          uuid NOT NULL REFERENCES ep.voice_sessions(id) ON DELETE CASCADE,
  user_id             integer NOT NULL,
  turn_index          int  NOT NULL,
  speaker             text NOT NULL CHECK (speaker IN ('learner','tutor','other')),
  audio_s3_uri        text,
  duration_ms         int,
  transcript_stream   text,
  transcript_verbatim text,
  words_json          jsonb,
  filler_count        int,
  wpm                 real,
  articulation_rate   real,
  mean_length_run     real,
  long_pause_count    int,
  azure_capt_json     jsonb,
  speechace_json      jsonb,
  local_capt_json     jsonb,
  created_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (session_id, turn_index, speaker)
)""",
    """CREATE TABLE ep.error_nodes (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id          integer NOT NULL,
  taxonomy         text NOT NULL CHECK (taxonomy IN ('pb_epenthesis','pb_palatalization','vowel_collapse','stress_timing',
                                                     'pro_drop_syntax','passive_overlap','collocation_gap','pragmatic_hedging')),
  pattern_key      text NOT NULL,
  description      text NOT NULL,
  example_wrong    text,
  example_right    text,
  recurrence_count int  NOT NULL DEFAULT 1,
  ewma_mastery     real NOT NULL DEFAULT 0,
  embedding        vector(1536),
  fts              tsvector GENERATED ALWAYS AS (to_tsvector('english', pattern_key || ' ' || description)) STORED,
  first_seen_at    timestamptz NOT NULL DEFAULT now(),
  last_seen_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, taxonomy, pattern_key)
)""",
    """CREATE INDEX error_nodes_embedding_hnsw ON ep.error_nodes USING hnsw (embedding vector_cosine_ops)""",
    """CREATE INDEX error_nodes_fts ON ep.error_nodes USING gin (fts)""",
    """CREATE TABLE ep.spoken_cards (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id             integer NOT NULL,
  error_node_id       uuid REFERENCES ep.error_nodes(id) ON DELETE SET NULL,
  source              text NOT NULL CHECK (source IN ('insight','mining','manual','human_session')),
  source_session_id   uuid REFERENCES ep.voice_sessions(id) ON DELETE SET NULL,
  prompt_cue          text NOT NULL,
  target_sentence     text NOT NULL,
  register_casual     text,
  register_native     text,
  register_formal     text,
  target_ipa          text,
  reference_audio_url text,
  pb_trap_tip         text,
  tags                text[] NOT NULL DEFAULT '{}',
  status              text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','active','suspended','archived')),
  fsrs_state_json     jsonb,
  due_at              timestamptz,
  desired_retention   real NOT NULL DEFAULT 0.90,
  anki_note_id        bigint,
  created_at          timestamptz NOT NULL DEFAULT now()
)""",
    """CREATE INDEX spoken_cards_due ON ep.spoken_cards (user_id, status, due_at)""",
    """CREATE TABLE ep.spoken_review_logs (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  card_id             uuid NOT NULL REFERENCES ep.spoken_cards(id),
  user_id             integer NOT NULL,
  rating              smallint NOT NULL CHECK (rating BETWEEN 1 AND 4),
  mode                text NOT NULL CHECK (mode IN ('active_drill','shadowing_take','spontaneous_live','anki_mobile')),
  pron_score          real,
  prosody_score       real,
  fluency_score       real,
  recall_latency_ms   int,
  heard_ipa           text,
  semantic_json       jsonb,
  is_override         boolean NOT NULL DEFAULT false,
  utterance_id        uuid REFERENCES ep.utterances(id),
  review_datetime_utc timestamptz NOT NULL
)""",
    """CREATE INDEX review_logs_card ON ep.spoken_review_logs (card_id, review_datetime_utc)""",
    """CREATE TABLE ep.session_insights (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session_id    uuid NOT NULL REFERENCES ep.voice_sessions(id) ON DELETE CASCADE,
  version       smallint NOT NULL,
  model         text NOT NULL,
  insights_json jsonb NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (session_id, version)
)""",
    """CREATE TABLE ep.activities (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id           integer NOT NULL,
  type              text NOT NULL CHECK (type IN ('minimal_pairs','shadowing','self_repair_drill','chunk_drill',
                                                  'register_rewrite','pragmatics_roleplay','four_three_two','mining','word_game')),
  strand            text NOT NULL CHECK (strand IN ('input','study','fluency','output')),
  title             text NOT NULL,
  why_pt            text NOT NULL,
  payload_json      jsonb NOT NULL DEFAULT '{}',
  error_node_id     uuid REFERENCES ep.error_nodes(id) ON DELETE SET NULL,
  source_session_id uuid REFERENCES ep.voice_sessions(id) ON DELETE SET NULL,
  estimated_minutes int  NOT NULL DEFAULT 5,
  status            text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','scheduled','done','skipped')),
  due_on            date,
  completed_at      timestamptz,
  result_json       jsonb
)""",
    """CREATE TABLE ep.daily_plans (
  user_id        integer NOT NULL,
  day            date NOT NULL,
  plan_json      jsonb NOT NULL,
  adherence_json jsonb,
  PRIMARY KEY (user_id, day)
)""",
    """CREATE TABLE ep.cefr_snapshots (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id               integer NOT NULL,
  week_start            date NOT NULL,
  cefr_pron             text,
  cefr_fluency          text,
  cefr_grammar          text,
  cefr_vocab            text,
  cefr_coherence        text,
  pb_interference_index real,
  filler_rate_per_100w  real,
  wpm                   real,
  mean_length_run       real,
  source                text NOT NULL CHECK (source IN ('speechace','rubric')),
  fusion_audit_md       text,
  created_at            timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, week_start)
)""",
    """CREATE TABLE ep.fsrs_parameters (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id     integer NOT NULL,
  preset      text NOT NULL DEFAULT 'spoken' CHECK (preset IN ('spoken','words')),
  params      jsonb NOT NULL,
  log_loss    real,
  n_reviews   int  NOT NULL,
  is_active   boolean NOT NULL DEFAULT false,
  created_at  timestamptz NOT NULL DEFAULT now()
)""",
    """CREATE TABLE ep.words (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id               integer NOT NULL,
  term                  text NOT NULL,
  term_norm             text NOT NULL,
  pos                   text,
  ipa                   text,
  translation_main      text,
  translations_accepted text[] NOT NULL DEFAULT '{}',
  homophones            text[] NOT NULL DEFAULT '{}',
  example_en            text,
  example_pt            text,
  false_friend_note     text,
  audio_json            jsonb,
  source                text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','insight','mining','import')),
  source_ref            text,
  status                text NOT NULL DEFAULT 'enriching'
                        CHECK (status IN ('enriching','needs_review','ready','suspended','archived','error')),
  fsrs_state_json       jsonb,
  due_at                timestamptz,
  created_at            timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, term_norm)
)""",
    """CREATE INDEX words_due ON ep.words (user_id, status, due_at)""",
    """CREATE TABLE ep.word_distractors (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  word_id            uuid NOT NULL REFERENCES ep.words(id) ON DELETE CASCADE,
  step               text NOT NULL CHECK (step IN ('listen','translate')),
  option_text        text NOT NULL,
  kind               text NOT NULL CHECK (kind IN ('minimal_pair','phonetic_neighbor','orthographic_neighbor','user_bank',
                                                   'false_friend','semantic_neighbor','distractor_translation')),
  similarity         real,
  validated          boolean NOT NULL DEFAULT false,
  reported_ambiguous int NOT NULL DEFAULT 0,
  UNIQUE (word_id, step, option_text)
)""",
    """CREATE TABLE ep.word_game_sessions (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       integer NOT NULL,
  mode          text NOT NULL CHECK (mode IN ('endless','time_attack_60','time_attack_120')),
  started_at    timestamptz NOT NULL DEFAULT now(),
  ended_at      timestamptz,
  words_seen    int NOT NULL DEFAULT 0,
  words_correct int NOT NULL DEFAULT 0,
  best_streak   int NOT NULL DEFAULT 0,
  median_rt_ms  int
)""",
    """CREATE TABLE ep.word_game_answers (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  session_id   uuid NOT NULL REFERENCES ep.word_game_sessions(id),
  word_id      uuid NOT NULL REFERENCES ep.words(id),
  step         text NOT NULL CHECK (step IN ('listen','translate','pronounce')),
  options_json jsonb,
  chosen       text,
  is_correct   boolean,
  rt_ms        int,
  replays      smallint NOT NULL DEFAULT 0,
  voice        text,
  audio_s3_uri text,
  capt_json    jsonb,
  answered_at  timestamptz NOT NULL DEFAULT now()
)""",
    """CREATE TABLE ep.word_review_logs (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  word_id             uuid NOT NULL REFERENCES ep.words(id),
  user_id             integer NOT NULL,
  rating              smallint NOT NULL CHECK (rating BETWEEN 1 AND 4),
  mode                text NOT NULL CHECK (mode IN ('game_due','game_new','game_free','spontaneous_live')),
  session_id          uuid REFERENCES ep.word_game_sessions(id),
  review_datetime_utc timestamptz NOT NULL
)""",
    """CREATE INDEX word_review_logs_word ON ep.word_review_logs (word_id, review_datetime_utc)""",
    """CREATE TABLE ep.provider_usage (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts          timestamptz NOT NULL DEFAULT now(),
  provider    text NOT NULL,
  model       text NOT NULL,
  profile     text NOT NULL,
  unit        text NOT NULL,
  qty         numeric NOT NULL,
  cost_usd    numeric NOT NULL,
  latency_ms  int,
  session_id  uuid,
  meta        jsonb
)""",
    """CREATE INDEX provider_usage_ts ON ep.provider_usage (ts)""",
    """CREATE FUNCTION ep.ep_reject_mutation() RETURNS trigger
LANGUAGE plpgsql
AS $ep$
BEGIN
  IF TG_OP = 'DELETE'
     AND current_setting('ep.append_only_maintenance', true) = 'on' THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'ep append-only: mutation rejected'
    USING ERRCODE = 'restrict_violation',
          DETAIL = TG_TABLE_NAME || ' ' || TG_OP;
END;
$ep$""",
    """CREATE TRIGGER spoken_review_logs_append_only BEFORE UPDATE OR DELETE ON ep.spoken_review_logs FOR EACH ROW EXECUTE FUNCTION ep.ep_reject_mutation()""",
    """CREATE TRIGGER word_review_logs_append_only BEFORE UPDATE OR DELETE ON ep.word_review_logs FOR EACH ROW EXECUTE FUNCTION ep.ep_reject_mutation()""",
    """CREATE TRIGGER word_game_answers_append_only BEFORE UPDATE OR DELETE ON ep.word_game_answers FOR EACH ROW EXECUTE FUNCTION ep.ep_reject_mutation()""",
    """ALTER TABLE ep.voice_sessions ADD CONSTRAINT voice_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.utterances ADD CONSTRAINT utterances_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.error_nodes ADD CONSTRAINT error_nodes_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.spoken_cards ADD CONSTRAINT spoken_cards_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.spoken_review_logs ADD CONSTRAINT spoken_review_logs_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.activities ADD CONSTRAINT activities_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.daily_plans ADD CONSTRAINT daily_plans_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.cefr_snapshots ADD CONSTRAINT cefr_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.fsrs_parameters ADD CONSTRAINT fsrs_parameters_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.words ADD CONSTRAINT words_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.word_game_sessions ADD CONSTRAINT word_game_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
    """ALTER TABLE ep.word_review_logs ADD CONSTRAINT word_review_logs_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id)""",
)


#: Objects created by :func:`upgrade`; the trigger functions live in ``ep`` and are
#: removed by the schema drop.  Extensions are cluster-wide and stay in place.
EP_DOWNGRADE: tuple[str, ...] = ("DROP SCHEMA IF EXISTS ep CASCADE",)


def upgrade() -> None:
    """Apply every statement of the frozen canonical block (ROADMAP §3.5)."""
    for statement in EP_DDL:
        op.execute(statement)


def downgrade() -> None:
    """Remove the whole ``ep`` schema, leaving the extension untouched."""
    for statement in EP_DOWNGRADE:
        op.execute(statement)
