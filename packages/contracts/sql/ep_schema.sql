-- GERADO DE ROADMAP.md — não edite; edite o ROADMAP e rode scripts/roadmap_sync.py --write
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE SCHEMA IF NOT EXISTS ep;

CREATE TABLE ep.voice_sessions (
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
);

CREATE TABLE ep.utterances (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session_id          uuid NOT NULL REFERENCES ep.voice_sessions(id) ON DELETE CASCADE,
  user_id             integer NOT NULL,
  turn_index          int  NOT NULL,
  speaker             text NOT NULL CHECK (speaker IN ('learner','tutor','other')),
  audio_s3_uri        text,
  duration_ms         int,
  transcript_stream   text,          -- STT do diálogo: só exibição, NUNCA evidência
  transcript_verbatim text,          -- AssemblyAI: disfluencies=true, format_text=false
  words_json          jsonb,         -- timestamps por palavra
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
);

CREATE TABLE ep.error_nodes (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id          integer NOT NULL,
  taxonomy         text NOT NULL CHECK (taxonomy IN ('pb_epenthesis','pb_palatalization','vowel_collapse','stress_timing',
                                                     'pro_drop_syntax','passive_overlap','collocation_gap','pragmatic_hedging')),
  pattern_key      text NOT NULL,
  description      text NOT NULL,
  example_wrong    text,
  example_right    text,
  recurrence_count int  NOT NULL DEFAULT 1,
  ewma_mastery     real NOT NULL DEFAULT 0,            -- 0 = fraco · 1 = dominado
  embedding        vector(1536),                       -- dimensão do perfil "embeddings" (§3.6)
  fts              tsvector GENERATED ALWAYS AS (to_tsvector('english', pattern_key || ' ' || description)) STORED,
  first_seen_at    timestamptz NOT NULL DEFAULT now(),
  last_seen_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, taxonomy, pattern_key)
);
CREATE INDEX error_nodes_embedding_hnsw ON ep.error_nodes USING hnsw (embedding vector_cosine_ops);
CREATE INDEX error_nodes_fts ON ep.error_nodes USING gin (fts);

CREATE TABLE ep.spoken_cards (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id             integer NOT NULL,
  error_node_id       uuid REFERENCES ep.error_nodes(id) ON DELETE SET NULL,
  source              text NOT NULL CHECK (source IN ('insight','mining','manual','human_session')),
  source_session_id   uuid REFERENCES ep.voice_sessions(id) ON DELETE SET NULL,
  prompt_cue          text NOT NULL,                   -- pista situacional em PT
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
);
CREATE INDEX spoken_cards_due ON ep.spoken_cards (user_id, status, due_at);

CREATE TABLE ep.spoken_review_logs (                   -- append-only: trigger bloqueia UPDATE/DELETE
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
);
CREATE INDEX review_logs_card ON ep.spoken_review_logs (card_id, review_datetime_utc);

CREATE TABLE ep.session_insights (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session_id    uuid NOT NULL REFERENCES ep.voice_sessions(id) ON DELETE CASCADE,
  version       smallint NOT NULL,                     -- 1 = só texto (T3.5) · 2 = multimodal (T6.3)
  model         text NOT NULL,
  insights_json jsonb NOT NULL,                        -- valida contra content/schemas/session_insights.json
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (session_id, version)
);

CREATE TABLE ep.activities (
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
);

CREATE TABLE ep.daily_plans (
  user_id        integer NOT NULL,
  day            date NOT NULL,
  plan_json      jsonb NOT NULL,                       -- itens, minutos por pilar, justificativas
  adherence_json jsonb,                                -- minutos reais por pilar
  PRIMARY KEY (user_id, day)
);

CREATE TABLE ep.cefr_snapshots (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id               integer NOT NULL,
  week_start            date NOT NULL,
  cefr_pron             text,                          -- A0..C2
  cefr_fluency          text,
  cefr_grammar          text,
  cefr_vocab            text,
  cefr_coherence        text,
  pb_interference_index real,
  filler_rate_per_100w  real,
  wpm                   real,
  mean_length_run       real,
  source                text NOT NULL CHECK (source IN ('speechace','rubric')),
  fusion_audit_md       text,                          -- texto da auditoria mensal (dado, não documentação)
  created_at            timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, week_start)
);

CREATE TABLE ep.fsrs_parameters (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id     integer NOT NULL,
  preset      text NOT NULL DEFAULT 'spoken' CHECK (preset IN ('spoken','words')),
  params      jsonb NOT NULL,                          -- 21 pesos FSRS-6
  log_loss    real,
  n_reviews   int  NOT NULL,
  is_active   boolean NOT NULL DEFAULT false,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE ep.words (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id               integer NOT NULL,
  term                  text NOT NULL,                 -- como você cadastrou (EN)
  term_norm             text NOT NULL,                 -- normalizado para dedup
  pos                   text,                          -- classe gramatical
  ipa                   text,
  translation_main      text,                          -- PT
  translations_accepted text[] NOT NULL DEFAULT '{}',  -- outras traduções corretas: nunca viram distrator
  homophones            text[] NOT NULL DEFAULT '{}',  -- nunca viram distrator na escuta
  example_en            text,
  example_pt            text,
  false_friend_note     text,
  audio_json            jsonb,                         -- [{voice, accent, speed, url}], ≥ 4 vozes
  source                text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','insight','mining','import')),
  source_ref            text,
  status                text NOT NULL DEFAULT 'enriching'
                        CHECK (status IN ('enriching','needs_review','ready','suspended','archived','error')),
  fsrs_state_json       jsonb,                         -- FSRS-6, preset 'words'
  due_at                timestamptz,
  created_at            timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, term_norm)
);
CREATE INDEX words_due ON ep.words (user_id, status, due_at);

CREATE TABLE ep.word_distractors (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  word_id            uuid NOT NULL REFERENCES ep.words(id) ON DELETE CASCADE,
  step               text NOT NULL CHECK (step IN ('listen','translate')),
  option_text        text NOT NULL,
  kind               text NOT NULL CHECK (kind IN ('minimal_pair','phonetic_neighbor','orthographic_neighbor','user_bank',
                                                   'false_friend','semantic_neighbor','distractor_translation')),
  similarity         real,                             -- quão confundível (0–1)
  validated          boolean NOT NULL DEFAULT false,   -- passou em "só uma resposta certa"
  reported_ambiguous int NOT NULL DEFAULT 0,           -- reportes de "opção ambígua" no jogo
  UNIQUE (word_id, step, option_text)
);

CREATE TABLE ep.word_game_sessions (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       integer NOT NULL,
  mode          text NOT NULL CHECK (mode IN ('endless','time_attack_60','time_attack_120')),
  started_at    timestamptz NOT NULL DEFAULT now(),
  ended_at      timestamptz,
  words_seen    int NOT NULL DEFAULT 0,
  words_correct int NOT NULL DEFAULT 0,
  best_streak   int NOT NULL DEFAULT 0,
  median_rt_ms  int
);

CREATE TABLE ep.word_game_answers (                    -- append-only: uma linha por etapa respondida
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  session_id   uuid NOT NULL REFERENCES ep.word_game_sessions(id),
  word_id      uuid NOT NULL REFERENCES ep.words(id),
  step         text NOT NULL CHECK (step IN ('listen','translate','pronounce')),
  options_json jsonb,                                  -- opções na ordem exibida + índice correto + seed
  chosen       text,
  is_correct   boolean,
  rt_ms        int,                                    -- tempo de reação da etapa
  replays      smallint NOT NULL DEFAULT 0,
  voice        text,
  audio_s3_uri text,                                   -- só na etapa 'pronounce' (T6.5)
  capt_json    jsonb,                                  -- só na etapa 'pronounce' (T6.5)
  answered_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE ep.word_review_logs (                     -- append-only, UTC: entrada do FSRS preset 'words'
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  word_id             uuid NOT NULL REFERENCES ep.words(id),
  user_id             integer NOT NULL,
  rating              smallint NOT NULL CHECK (rating BETWEEN 1 AND 4),
  mode                text NOT NULL CHECK (mode IN ('game_due','game_new','game_free','spontaneous_live')),
  session_id          uuid REFERENCES ep.word_game_sessions(id),
  review_datetime_utc timestamptz NOT NULL
);
CREATE INDEX word_review_logs_word ON ep.word_review_logs (word_id, review_datetime_utc);

CREATE TABLE ep.provider_usage (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts          timestamptz NOT NULL DEFAULT now(),
  provider    text NOT NULL,
  model       text NOT NULL,
  profile     text NOT NULL,
  unit        text NOT NULL,                           -- tokens_in | tokens_out | audio_seconds | characters | units_15s
  qty         numeric NOT NULL,
  cost_usd    numeric NOT NULL,
  latency_ms  int,
  session_id  uuid,
  meta        jsonb
);
CREATE INDEX provider_usage_ts ON ep.provider_usage (ts);

CREATE TABLE ep.provider_credentials (                -- BYOK: ciphertext AEAD, master key fora do banco
  provider      text PRIMARY KEY,                     -- openai | openrouter
  ciphertext    text NOT NULL,                        -- v1.<base64url(nonce12||ciphertext||tag16)>
  last4         text NOT NULL,                        -- últimos 4 caracteres (só identificação na UI)
  key_version   int  NOT NULL DEFAULT 1,              -- versão do envelope, para rotação com recifra
  validated_at  timestamptz,                          -- última validação online bem-sucedida
  updated_at    timestamptz NOT NULL DEFAULT now(),
  metadata_json jsonb NOT NULL DEFAULT '{}'           -- metadados saneados da validação, nunca a chave
);
