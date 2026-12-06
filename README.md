<div align="center">

# Capi Languages

[![License](https://img.shields.io/badge/license-AGPL%20v3-blue?style=flat-square)](LICENSE)
![Next.js](https://img.shields.io/badge/next.js-16-black?style=flat-square)
![Python](https://img.shields.io/badge/python-3.14-blue?style=flat-square)
[![Self-hosted](https://img.shields.io/badge/self--hosted-yes-orange?style=flat-square)](#quick-start)
[![Releases](https://img.shields.io/badge/releases-CHANGELOG.md-brightgreen?style=flat-square)](CHANGELOG.md)

<img src="assets/capi-logo.png" alt="Capi Languages — Capi, your spoken-English tutor" width="900" />

**Capi talks with you, keeps the mistakes you really made, turns them into spoken cards, and measures the progress.**

[Quick start](#quick-start) · [Architecture](ROADMAP.md) · [Development](DEVELOPMENT.md) · [Capi avatar](#capi-avatar-and-real-time-lipsync)

</div>

## What it is

Capi Languages is a personal, BYOK (*bring your own key*) laboratory for spoken English:
a voice tutor with an animated Capi, an objective audit of what you actually said, and a
closed loop from conversation to flashcards.

- **Capi, the speaking tutor.** Anti-sycophancy voice conversation with at most one critical
  correction per turn and self-repair prompts instead of silent recasts.
- **The Capi avatar.** The capybara speaks with **real-time lipsync computed from the audio**
  (Web Audio → 12 visemes at 30 fps, no network round-trip) and varies its gestures through
  seeded acting plans. Preview: `/capi-preview`.
- **Verbatim evidence.** The literal transcript keeps fillers, false starts and repetitions;
  fluency is measured (WPM, articulation rate, mean length of run, long pauses, fillers/100w).
- **Spoken spaced repetition.** FSRS-6 spoken cards with oral review, takes with guided audio
  speeds, and hidden reinjection of due cards into the next conversation.
- **A daily plan.** Four Strands budget (input, output, study, fluency), a vocabulary game with
  multi-voice audio (HVPT) and a monthly CEFR audit.
- **BYOK only.** OpenAI and OpenRouter keys are entered in the UI, validated online and stored
  encrypted (`AES-256-GCM`). Acoustic pronunciation assessment (CAPT) is **off by design** in
  this BYOK build: pronunciation is reported as *not measured*, never invented.
- **Privacy first.** Raw learner audio expires after 90 days, "delete my audios" is one click,
  and human-conversation uploads require explicit consent.

## Stack

- `backend/` — Python 3.14, FastAPI, SQLAlchemy/Alembic, PostgreSQL 16 + pgvector, Redis 7.
- `frontend/` — Next.js 16 App Router, React 19, TypeScript, Tailwind, next-intl.
- Object storage — MinIO (S3 compatible) for audio; the voice engine (LiveKit + Pipecat) is
  optional and lives in `services/voice-engine/`; the offline CAPT service in
  `services/capt-local/` is kept for forks.
- The Capi avatar is rendered by [`capi-animation-engine`](https://www.npmjs.com/package/capi-animation-engine).

## Quick start

The supported way to run the whole application is Docker Compose.

1. Clone the repository and enter it.
2. Create the environment file and fill in the secrets:

   ```bash
   cp .env.example .env
   # POSTGRES_PASSWORD, REDIS_PASSWORD, SECRET_KEY       (openssl rand -hex 32)
   # MINIO_ACCESS_KEY, MINIO_SECRET_KEY                  (openssl rand -hex 24)
   # EP_SERVICE_TOKEN                                    (openssl rand -hex 32)
   # EP_SITE_ADDRESS (domain, Tailscale name or localhost)
   # EP_ACME_EMAIL (public domain only), COOKIE_SECURE=true with HTTPS
   ```

3. Start the stack:

   ```bash
   docker compose --profile ext up -d --build
   curl -fsS "https://$EP_SITE_ADDRESS/api/ext/health"
   ```

4. Open the app, create the account and, on the **AI keys** screen, paste an OpenAI key and an
   OpenRouter key. The app releases the tutor once both are validated.

On Windows use Docker Desktop with WSL 2; on Linux use Docker Engine and the same commands.
Optional profiles: `--profile voice` (local voice engine) and `--profile capt` (local CAPT,
fork-only). Raw audio is kept in MinIO and expires after `EP_AUDIO_RETENTION_DAYS` (90 by default).

## Capi avatar and real-time lipsync

The tutor and the preview screen share one pipeline (`frontend/src/features/capi-avatar/`):

1. The audio source — a tutor `<audio>` element, a `MediaStream` from the microphone or a
   LiveKit track — is routed through a Web Audio analyser.
2. Every 33 ms the engine DSP turns the PCM window into acoustic features (level, voicing, zero
   crossings, low/high frequency ratio, spectral flux); a documented classifier maps them to the
   engine's 12-viseme alphabet and the mouth opening.
3. Independently, a seeded gesture plan (poses, expressions, gaze, head nods) is compiled with the
   engine's timeline format and rotated every 20 s, so gestures vary with the mood of the scene
   (*explaining*, *listening*, *idle*, *celebrating*).
4. The avatar renders with `capi-animation-engine`'s SVG renderer — no Remotion, no per-utterance
   video generation, no API call.

Open `/capi-preview` after starting the app to try the 7 s sample, your microphone or a local
audio file, and to switch between the nine engine characters.

## Development

```bash
./scripts/bootstrap.sh                       # exact toolchain from scripts/toolchain.env
./scripts/local.sh backend pytest tests_ext  # backend extension suite
./scripts/local.sh frontend npm run lint
./scripts/local.sh frontend npx tsc --noEmit
./scripts/local.sh frontend npm test -- --run
```

`ROADMAP.md` is the single source of truth for the plan, architecture, decisions and live records;
`specs/` holds the technical contracts. Read `DEVELOPMENT.md` for the interactive Compose workflow.

## Repository

- `backend/` — API (`app/`), extension (`app/ext/`), migrations, tests.
- `frontend/` — App Router pages, features (`src/features/`), components, tests.
- `packages/contracts/` — generated event, SQL and schema contracts.
- `services/` — voice engine and optional local CAPT service.
- `infra/` — Caddy, Dockerfiles, backup and deployment assets.
- `ROADMAP.md` · `specs/` · `CHANGELOG.md` — documentation.

## Contributing

- Read `AGENTS.md` and the relevant specification before changing behavior.
- Conventional Commits and one scoped pull request per change; the default branch only accepts
  squash merges and requires green checks.
- Report security issues privately as described in `SECURITY.md`.

This repository is an independent project. The original FreeLingo project is **not tracked** as an
upstream remote; contributions to it can still be proposed voluntarily, but they are not part of the
normal workflow here.

## License and attribution

Capi Languages is distributed under the **GNU Affero General Public License v3.0** (`LICENSE`).

It is a derivative work of **FreeLingo** by Arturo Carretero Calvo
([artcc/freelingo](https://github.com/artcc/freelingo)), also AGPL-3.0. The original copyright and
attribution are retained; third-party components and their licenses are listed in
`THIRD_PARTY_NOTICES.txt`.

© 2026 Capi Languages · maintained by [@frederico-kluser](https://github.com/frederico-kluser)
