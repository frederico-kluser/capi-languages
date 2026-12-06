"""Runtime settings for the english-project extension (ROADMAP §3.9).

The extension deliberately does **not** import ``app.core.config``: upstream owns
its own settings object, and coupling to it would turn every upstream refactor
into a merge conflict (ROADMAP §3.1).  Instead we declare the environment
contract of §3.9 here, with safe defaults so the backend can boot (and the test
suite can run) without a single secret.

Secrets are only ever read on the server (ROADMAP §3.1, rule 6).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict

Profile = Literal["lite", "elite", "ultra"]


class ExtSettings(BaseSettings):
    """Environment contract of the extension (every variable is optional)."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Feature switch -----------------------------------------------------
    EP_ENABLED: bool = True
    EP_ACTIVE_PROFILE: Profile = "elite"
    EP_REPO_ROOT: str = ""
    EP_TEST_MODE: bool = False

    # --- Extension behaviour ------------------------------------------------
    #: Where generated reference audio is stored. Empty means "decide": MinIO in
    #: production, the in-memory store under EP_TEST_MODE.
    EP_TTS_STORE: Literal["", "minio", "local", "memory"] = ""
    #: Tutor memory store: json (a file under EP_TUTOR_MEMORY_DIR) or memory.
    EP_TUTOR_MEMORY_STORE: Literal["json", "memory"] = "json"
    EP_TUTOR_MEMORY_DIR: str = ""
    #: Comma-separated praise phrases the tutor must never use (T3.1 guards).
    EP_TUTOR_PRAISE_BLOCKLIST: str = ""
    #: The learner's goal, rendered in the session tail.
    EP_LEARNER_GOAL: str = "Speak English confidently at work (meetings, negotiation, interviews)."
    #: Anki bridge (T7.3): off by default, opt in with EP_ANKI_ENABLED=true.
    EP_ANKI_ENABLED: bool = False
    #: Full request URL of AnkiConnect (or of the headless server's ``/api``).
    EP_ANKI_BASE_URL: str = "http://127.0.0.1:8765"
    #: Optional API key of the headless anki-connect-server.
    EP_ANKI_API_KEY: str = ""
    EP_ANKI_TIMEOUT_S: float = Field(default=10.0, gt=0)
    EP_ANKI_MAX_RETRIES: int = Field(default=2, ge=0, le=5)
    #: Dedicated mirror note type and deck of the exported spoken cards.
    EP_ANKI_NOTE_TYPE: str = "EP Spoken Card"
    EP_ANKI_DECK: str = "English::Spoken"
    #: Decks mined by asbplayer/Yomitan: sentences and word notes.
    EP_ANKI_MINING_DECK: str = "English::Mining"
    EP_ANKI_VOCAB_DECK: str = "English::Vocabulary"
    #: Mirror a card as soon as it becomes active (worker ``anki_export``).
    EP_ANKI_EXPORT_ON_CREATE: bool = True
    #: Import the Anki mobile reviews as ``anki_mobile`` logs (ADR-005).
    EP_ANKI_IMPORT_REVIEWS: bool = True
    #: Daily audio episode (T7.4): kill switch, shape and the daily cost limit.
    EP_EPISODE_ENABLED: bool = True
    EP_EPISODE_DUE_CARDS: int = Field(default=10, ge=1, le=20)
    EP_EPISODE_TARGET_SECONDS: int = Field(default=300, ge=60, le=900)
    EP_EPISODE_PAUSE_MS: int = Field(default=3000, ge=250, le=20000)
    EP_EPISODE_SCRIPT_PROFILE: str = "voice_fast"
    EP_EPISODE_TTS_PROFILE: str = "tts_reference"
    EP_EPISODE_VOICES: int = Field(default=2, ge=1, le=4)
    EP_EPISODE_DAILY_COST_LIMIT_USD: float = Field(default=0.75, ge=0)
    EP_EPISODE_NOTES_MAX_CHARS: int = Field(default=1200, ge=40, le=8000)
    EP_EPISODE_NOTES_LOOKBACK_DAYS: int = Field(default=3, ge=0, le=31)
    EP_EPISODE_MAX_ATTEMPTS: int = Field(default=2, ge=1, le=3)
    #: Local offset of the 05:00 job (Brazil has no DST: -3 is exact).
    EP_EPISODE_UTC_OFFSET_H: float = Field(default=-3.0, ge=-12, le=14)

    # --- Human tutor dossier and human conversations (T7.5) -----------------
    #: The 5 fossilised errors of the tutor dossier (ROADMAP §7 T7.5).
    EP_DOSSIER_TOP_ERRORS: int = Field(default=5, ge=1, le=20)
    #: The 3 real audio clips of the tutor dossier.
    EP_DOSSIER_CLIPS: int = Field(default=3, ge=0, le=10)
    #: Weeks of ``ep.cefr_snapshots`` shown in the fluency trend.
    EP_DOSSIER_TREND_WEEKS: int = Field(default=8, ge=1, le=52)
    #: Maximum number of diarised turns of one uploaded human conversation.
    EP_HUMAN_MAX_TURNS: int = Field(default=400, ge=1, le=1000)
    #: Maximum characters of a pasted human-conversation transcript.
    EP_HUMAN_MAX_TEXT_CHARS: int = Field(default=20_000, ge=200, le=200_000)

    # --- Data stores --------------------------------------------------------
    EP_DATABASE_URL: str = ""
    DATABASE_URL: str = ""
    REDIS_URL: str = "redis://localhost:6379/0"
    EP_EVENT_TRANSPORT: Literal["redis_streams", "memory"] = "redis_streams"

    # --- Object storage (MinIO / S3) ---------------------------------------
    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin"  # noqa: S105 - local dev default only
    MINIO_BUCKET: str = "english-project"
    MINIO_SECURE: bool = False
    EP_SIGNED_URL_TTL_S: int = Field(default=900, ge=60)

    # --- Service-to-service -------------------------------------------------
    EP_SERVICE_TOKEN: str = "dev-service-token"  # noqa: S105 - local dev default only
    EP_BACKEND_INTERNAL_URL: str = "http://backend:8000"

    # --- LLM providers (BYOK) -----------------------------------------------
    #: Environment fallback of the two supported providers (DB > env in
    #: :mod:`app.ext.providers.keys`); the site stores validated keys encrypted.
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    #: Master key of the BYOK envelope (>= 32 chars, base64url or UTF-8).  When
    #: empty, :mod:`app.ext.providers.crypto` derives the key from ``SECRET_KEY``.
    EP_BYOK_SECRET: str = ""
    #: Timeout of one online key-validation call (metadata endpoints only).
    EP_BYOK_VALIDATE_TIMEOUT_S: float = Field(default=10.0, gt=0)

    # --- Upstream auth seam --------------------------------------------------
    #: Signing secret of the upstream JWT (same ``SECRET_KEY`` of the image).
    #: Read by the BYOK master-key fallback; the JWT verification itself lives in
    #: ``app.core.security`` and is imported lazily by ``app.ext.api.deps``.
    SECRET_KEY: str = ""

    # --- Speech providers ---------------------------------------------------
    DEEPGRAM_API_KEY: str = ""
    ASSEMBLYAI_API_KEY: str = ""
    CARTESIA_API_KEY: str = ""
    ELEVENLABS_API_KEY: str = ""
    AZURE_SPEECH_KEY: str = ""
    AZURE_SPEECH_REGION: str = "brazilsouth"
    SPEECHACE_API_KEY: str = ""

    # --- LiveKit ------------------------------------------------------------
    LIVEKIT_URL: str = ""
    LIVEKIT_API_KEY: str = ""
    LIVEKIT_API_SECRET: str = ""
    LIVEKIT_TOKEN_TTL_S: int = Field(default=3600, ge=60)
    LIVEKIT_AGENT_NAME: str = "ep-voice-engine"

    # --- Budget and telemetry (ROADMAP §3.6 config/flags.yaml) --------------
    EP_MONTHLY_CAP_USD: float = Field(default=100.0, ge=0)
    EP_ALERT_THRESHOLD: float = Field(default=0.8, ge=0, le=1)
    EP_FX_BRL_PER_USD: float = Field(default=5.57, gt=0)
    EP_AUDIO_RETENTION_DAYS: int = Field(default=90, ge=1)
    #: Kill switch of the daily raw-audio sweep (T9.2).  False keeps every
    #: recording, including the over-90-day ones; the "erase my audios" route is
    #: the learner's own action and is never blocked by this flag.
    EP_AUDIO_RETENTION_ENABLED: bool = True
    EP_CAPT_ARCHIVE_HOURS: int = Field(default=5, ge=0)

    # --- Operational limits -------------------------------------------------
    #: Audit window of §3.4 step 8: how long the ``audit_tracker`` waits, counted
    #: from ``ep.voice_sessions.ended_at``, before it closes the session with
    #: ``partial``/``timeout`` instead of waiting for the missing evidence.
    EP_SESSION_AUDIT_TIMEOUT_S: int = Field(default=90, ge=1)
    #: How often the ``audit_tracker`` re-reads the learner turns while it waits
    #: inside that window (latency only: the evidence is read from the rows).
    EP_SESSION_AUDIT_POLL_S: float = Field(default=2.0, gt=0)
    EP_HTTP_TIMEOUT_S: float = Field(default=60.0, gt=0)

    # --- Tick scheduler (ROADMAP §3.4/§3.7, issue #18) -----------------------
    #: Producer of the canonical ``daily.tick``/``weekly.tick``/``cefr.audit``
    #: events. On by default so the deployment needs no extra step; ``false``
    #: turns the compose service into a no-op that logs the disabled state.
    EP_SCHEDULER_ENABLED: bool = True
    #: Longest single sleep of the scheduler daemon, in seconds. Bounds how late
    #: a tick may be published and how quickly a SIGTERM is honoured.
    EP_SCHEDULER_POLL_S: float = Field(default=30.0, gt=0, le=3600)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sqlalchemy_url(self) -> str:
        """Resolve the database URL, falling back to a local SQLite file."""
        for candidate in (self.EP_DATABASE_URL, self.DATABASE_URL):
            if candidate:
                return candidate
        local = Path(self.repo_root) / ".local"
        local.mkdir(parents=True, exist_ok=True)
        return f"sqlite+aiosqlite:///{(local / 'ext.db').as_posix()}"

    @property
    def repo_root(self) -> Path:
        """Repository root: ``EP_REPO_ROOT`` or the nearest ancestor with ROADMAP.md."""
        if self.EP_REPO_ROOT:
            return Path(self.EP_REPO_ROOT).expanduser().resolve()
        current = Path(__file__).resolve()
        for parent in current.parents:
            if (parent / "ROADMAP.md").is_file():
                return parent
        # Deployed container: /app holds the backend, config is mounted at /config.
        return Path("/")

    def has(self, *names: str) -> bool:
        """True when every named provider key is configured."""
        return all(bool(getattr(self, name, "")) for name in names)


@lru_cache(maxsize=1)
def get_settings() -> ExtSettings:
    """Process-wide settings singleton (cached; call ``cache_clear`` in tests)."""
    return ExtSettings()
