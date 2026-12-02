#!/usr/bin/env python3
"""Closed-loop E2E runner (ROADMAP §7 T9.1).

Offline (the default) it proves the nine steps of §4 and the word-game cycle with
the real application modules and deterministic providers.  It writes nothing
outside the repository (the SQLite database lives in a temp directory unless
``--workdir``/``--database-url`` is given) and never touches the network.

    python eval/e2e/run_closed_loop.py
    python eval/e2e/run_closed_loop.py --report eval/reports/e2e_closed_loop.json
    python eval/e2e/run_closed_loop.py --live --audio-root <dir> --budget 1.0

``--live`` needs the provider keys and the golden-set recordings (d01/d10); it
refuses cleanly — never inventing a number — when either is missing.  The
latency/cost columns of §R4.1 stay "a medir" until a real run exists.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT, ROOT / "backend"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="call the real providers (needs keys)")
    parser.add_argument("--audio-root", type=Path, default=None, help="golden-set audio directory")
    parser.add_argument("--budget", type=float, default=1.0, help="hard cap in USD for --live")
    parser.add_argument("--report", type=Path, default=None, help="write the JSON report here")
    parser.add_argument("--database-url", default="", help="SQLAlchemy URL (default: temp SQLite)")
    parser.add_argument("--workdir", type=Path, default=None, help="directory of the temp SQLite")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate the fixtures and print the plan without writing any row",
    )
    args = parser.parse_args(argv)

    from eval.e2e import harness

    try:
        harness.prepare_environment(
            args.database_url or None,
            # A dry run never touches the workdir (no database is opened).
            workdir=None if args.dry_run else args.workdir,
            offline=not args.live,
        )
    except Exception as error:  # noqa: BLE001 - configuration failure, not a test failure
        print(f"Erro: {error} — Solução: revise o ambiente de execução.", file=sys.stderr)
        return 2

    if args.dry_run:
        return _dry_run(live=args.live, audio_root=args.audio_root)
    return _run(args)


def _dry_run(*, live: bool, audio_root: Path | None) -> int:
    from eval.e2e import fixtures

    print("[e2e] DRY RUN: no database row, no provider call")
    document = fixtures.golden_session()
    turns = fixtures.learner_turns(document)
    print(f"[e2e] golden session {document['id']!r}: {len(turns)} learner turn(s)")
    for turn in turns:
        deviations = fixtures.deviations_of(document, turn["utterance_id"])
        print(
            f"      {turn['utterance_id']}: {len(deviations)} deviation(s) → "
            f"{[item['word'] for item in deviations]}"
        )
    print("[e2e] steps: 1 conversation · 2 verbatim · 3 CAPT · 4 insight · 5 card audio · "
          "6 review · 7 reinjection · 8 spontaneous use · 9 FSRS")
    print("[e2e] word game: register · enrichment · distractors · audio · play · ranking")
    if live:
        from eval.e2e.closed_loop import live_prerequisites

        missing = live_prerequisites(audio_root=str(audio_root) if audio_root else None)
        if missing:
            print("[e2e] --live preconditions missing:")
            for item in missing:
                print(f"      - {item}")
            print(
                "Erro: --live indisponível — Solução: exporte as chaves e grave d01/d10 "
                "(ROADMAP §8 H1), depois rode com --audio-root."
            )
            return 1
        print("[e2e] --live preconditions: OK (real AssemblyAI/Azure/OpenRouter providers)")
    else:
        print("[e2e] offline preconditions: FakeTranscriber + scripted Azure + FakeRouter + TTS memory")
    return 0


def _run(args: argparse.Namespace) -> int:
    import asyncio

    from eval.e2e import closed_loop, harness, word_game_loop

    async def runner() -> int:
        await harness.start()
        try:
            report = await closed_loop.run_closed_loop(
                live=args.live, audio_root=str(args.audio_root) if args.audio_root else None,
                budget_usd=args.budget,
            )
            word_report = word_game_loop.WordGameReport(mode="live")
            if not args.live:
                word_report = await word_game_loop.run_word_game_loop()
            else:
                for step_id, name in (
                    ("1", "register the word"),
                    ("2", "enrichment"),
                    ("3", "validated distractors"),
                    ("4", "HVPT audio"),
                    ("5", "play listen → translate"),
                    ("6", "ranking update"),
                ):
                    word_report.steps.append(
                        word_game_loop.WordStep(
                            id=step_id,
                            name=name,
                            status="skip",
                            detail="offline-only cycle in this runner; no live word game was measured",
                        )
                    )
        finally:
            await harness.stop()
        for line in report.summary_lines():
            print(line)
        for line in word_report.summary_lines():
            print(line)
        combined = {
            "suite": "e2e",
            "mode": report.mode,
            "ok": report.ok and word_report.ok,
            "closed_loop": report.as_dict(),
            "word_game": word_report.as_dict(),
        }
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(
                json.dumps(combined, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            print(f"[e2e] report written to {args.report}")
        return 0 if combined["ok"] else 1

    try:
        return asyncio.run(runner())
    except closed_loop.LivePrerequisitesError as error:
        print(
            f"Erro: --live não pode rodar — Solução: {error}",
            file=sys.stderr,
        )
        return 1
    except word_game_loop.WordGamePrerequisitesError as error:
        print(f"Erro: {error} — Solução: verifique o ambiente e os fixtures.", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - an E2E failure is a clear, non-zero exit
        import traceback

        traceback.print_exc()
        print(
            f"Erro: o ciclo fechado falhou ({type(error).__name__}: {error}) — "
            "Solução: rode com --dry-run e verifique as fixtures.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
