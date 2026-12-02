"""Tests for the vocabulary bank, enrichment and distractor pools (T3.6, §4.5).

What is proven here, in the order of the acceptance criteria:

* ``term_norm``/idempotent creation: the same user + normalised term never
  duplicates, even when a concurrent insert wins the unique constraint;
* the status machine of ``ep.words.status``;
* enrichment with prompt A.8 through ``FakeRouter``: the row is written, the
  CMUdict IPA wins over the model's, a misspelling becomes ``needs_review`` with
  a suggestion (and an invented suggestion is dropped), usage is recorded and
  ``word.enriched`` is published;
* the corpus of **63 real words** (with the traps from the ROADMAP: ``sea/see``,
  ``read``, ``bat/bet``, ``actually``, ``pretend``, ``push``): every word gets a
  pool of at least 8 candidates per step, exactly 3 validated distractors per set
  and 100% "exactly one correct answer" sets;
* zero homophones and zero spelling variants in the listen pools, zero accepted
  translations in the translate pools;
* deterministic selection with a seed.

The suite never touches a paid provider: ``FakeRouter`` answers A.8 from the
recorded corpus table and a small local double answers A.9 from the lexicon.
"""

from __future__ import annotations

import json
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from sqlalchemy import func, select

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.core import config as ext_config  # noqa: E402
from app.ext.db.models import ProviderUsage, Word, WordDistractor  # noqa: E402
from app.ext.words import bank, distractors, enrichment, lexicon  # noqa: E402
from llm_router import FakeRouter, StructuredResult, Usage  # noqa: E402

USER = 11
OTHER_USER = 12


# --------------------------------------------------------------------------- #
# The corpus: 63 real words, the traps of ROADMAP §4.5 included
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class Entry:
    """One row of the recorded A.8 answer used by the suite."""

    term: str
    pos: str
    translation_main: str
    example_en: str
    example_pt: str
    translations_accepted: tuple[str, ...] = ()
    ipa: str | None = None
    false_friend_note: str | None = None
    homophones: tuple[str, ...] = ()


CORPUS: tuple[Entry, ...] = (
    Entry("sea", "noun", "mar", "The sea was calm this morning.",
          "O mar estava calmo esta manhã.", ("oceano",)),
    Entry("see", "verb", "ver", "I can see the deadline slipping.",
          "Consigo ver o prazo escorregando.", ("enxergar",)),
    Entry("read", "verb", "ler", "I read two reports before the meeting.",
          "Eu leio dois relatórios antes da reunião.", ipa="/ɹiːd/"),
    Entry("red", "adjective", "vermelho", "The red line marks the budget limit.",
          "A linha vermelha marca o limite do orçamento.", ("vermelha",)),
    Entry("reed", "noun", "junco", "The reed grows along the river.",
          "O junco cresce ao longo do rio."),
    Entry("bat", "noun", "morcego", "A bat flew over the stadium.",
          "Um morcego voou sobre o estádio."),
    Entry("bet", "verb", "apostar", "I bet the release slips two days.",
          "Aposto que o lançamento atrasa dois dias."),
    Entry("actually", "adverb", "na verdade",
          "Actually, the client approved the budget.",
          "Na verdade, o cliente aprovou o orçamento.", ("de fato", "realmente"),
          false_friend_note='actually = na verdade; "atualmente" is currently/nowadays.'),
    Entry("pretend", "verb", "fingir", "Do not pretend you did not hear the question.",
          "Não finja que não ouviu a pergunta.", ("simular",),
          false_friend_note='pretend = fingir; "pretender" is intend.'),
    Entry("push", "verb", "empurrar", "Push the release to next Monday.",
          "Empurre o lançamento para a próxima segunda.", (),
          false_friend_note='push = empurrar; "puxar" is pull.'),
    Entry("sheep", "noun", "ovelha", "The sheep crossed the road.",
          "A ovelha atravessou a estrada."),
    Entry("ship", "verb", "enviar", "We ship the release on Friday.",
          "Enviamos o lançamento na sexta.", ("embarcar",)),
    Entry("live", "verb", "morar", "I live twenty minutes from the office.",
          "Moro a vinte minutos do escritório.", ("viver",), ipa="/lɪv/"),
    Entry("leave", "verb", "sair", "We leave the office at six.",
          "Saímos do escritório às seis.", ("partir",)),
    Entry("sit", "verb", "sentar", "Sit here while I open the deck.",
          "Sente-se aqui enquanto abro a apresentação.", ("sentar-se",)),
    Entry("seat", "noun", "assento", "Take a seat, the review starts now.",
          "Sente-se, a revisão começa agora.", ("cadeira",)),
    Entry("fill", "verb", "preencher", "Fill in the template and send it back.",
          "Preencha o modelo e devolva.", ("completar",)),
    Entry("feel", "verb", "sentir", "I feel the proposal needs one more call.",
          "Sinto que a proposta precisa de mais uma ligação.", ("sentir-se",)),
    Entry("slip", "verb", "escorregar", "If we slip on the date, we lose the window.",
          "Se escorregarmos na data, perdemos a janela.", ("atrasar",)),
    Entry("sleep", "verb", "dormir", "I need to sleep before the trip.",
          "Preciso dormir antes da viagem."),
    Entry("chip", "noun", "chip", "The chip is cheap to test.",
          "O chip é barato de testar.", ("pastilha",)),
    Entry("cheap", "adjective", "barato", "A cheap fix is not always the right fix.",
          "Uma correção barata nem sempre é a correta.", ("barata",)),
    Entry("still", "adverb", "ainda", "We are still on track for Q3.",
          "Ainda estamos no prazo para o Q3."),
    Entry("steal", "verb", "roubar", "Do not steal the client's data.",
          "Não roube os dados do cliente."),
    Entry("steel", "noun", "aço", "The bridge uses steel beams.",
          "A ponte usa vigas de aço."),
    Entry("hit", "verb", "atingir", "The delay hit the launch date.",
          "O atraso atingiu a data de lançamento.", ("bater", "acertar")),
    Entry("heat", "noun", "calor", "The heat in the server room is a risk.",
          "O calor na sala dos servidores é um risco.", ("aquecimento",)),
    Entry("bin", "noun", "lixeira", "Put the old cables in the bin.",
          "Ponha os cabos velhos na lixeira."),
    Entry("bean", "noun", "feijão", "The bean harvest failed this year.",
          "A colheita de feijão falhou este ano.", ("grão",)),
    Entry("bad", "adjective", "ruim", "That is a bad assumption to build on.",
          "É uma premissa ruim para construir em cima.", ("mau",)),
    Entry("bed", "noun", "cama", "The hotel bed was too soft.",
          "A cama do hotel era macia demais."),
    Entry("said", "verb", "disse", "The client said the budget was approved.",
          "O cliente disse que o orçamento foi aprovado.", ("falou",)),
    Entry("sad", "adjective", "triste", "It is sad that the project ended early.",
          "É triste que o projeto tenha terminado cedo."),
    Entry("pen", "noun", "caneta", "Sign with the pen on the left.",
          "Assine com a caneta da esquerda."),
    Entry("pan", "noun", "panela", "Put the pan on the stove.",
          "Ponha a panela no fogão."),
    Entry("men", "noun", "homens", "Two men from finance called twice.",
          "Dois homens do financeiro ligaram duas vezes."),
    Entry("man", "noun", "homem", "The man from finance called twice.",
          "O homem do financeiro ligou duas vezes."),
    Entry("set", "verb", "definir", "We set the review for Thursday.",
          "Definimos a revisão para quinta.", ("ajustar", "marcar")),
    Entry("sat", "verb", "sentou", "She sat through the whole review.",
          "Ela sentou durante toda a revisão.", ("sentou-se",)),
    Entry("left", "adjective", "esquerda", "Take the left door after the stairs.",
          "Pegue a porta da esquerda depois da escada."),
    Entry("laughed", "verb", "riu", "The team laughed at the mockup.",
          "A equipe riu do protótipo.", ("riram",)),
    Entry("guess", "verb", "supor", "I guess the migration slips a week.",
          "Eu suponho que a migração atrase uma semana.", ("imaginar",)),
    Entry("gas", "noun", "gás", "The gas price went up again.",
          "O preço do gás subiu de novo.", ("combustível",)),
    Entry("met", "verb", "encontrou", "We met the client on Monday.",
          "Encontramos o cliente na segunda.", ("conheceu",)),
    Entry("mat", "noun", "tapete", "Leave the wet umbrella on the mat.",
          "Deixe o guarda-chuva molhado no tapete."),
    Entry("fool", "noun", "tolo", "Only a fool would sign that contract.",
          "Só um tolo assinaria esse contrato.", ("bobo",)),
    Entry("full", "adjective", "cheio", "The venue is full for Thursday.",
          "O local está cheio para quinta.", ("completo",)),
    Entry("pool", "noun", "piscina", "The hotel pool closes at ten.",
          "A piscina do hotel fecha às dez.", ("reserva",)),
    Entry("pull", "verb", "puxar", "Pull the report from the archive.",
          "Puxe o relatório do arquivo."),
    Entry("look", "verb", "olhar", "Look at the numbers before the review.",
          "Olhe os números antes da revisão.", ("parecer",)),
    Entry("could", "verb", "poderia", "Could you send the deck today?",
          "Você poderia enviar a apresentação hoje?", ("podia",)),
    Entry("stood", "verb", "ficou", "We stood our ground on scope.",
          "Ficamos firmes no escopo.", ("permaneceu",)),
    Entry("should", "verb", "deveria", "Should we push the release?",
          "Deveríamos adiar o lançamento?"),
    Entry("wood", "noun", "madeira", "The table is made of wood.",
          "A mesa é feita de madeira."),
    Entry("would", "verb", "iria", "Would you send the file today?",
          "Você enviaria o arquivo hoje?", ("faria", "seria")),
    Entry("plain", "adjective", "simples", "Give me a plain answer.",
          "Dê-me uma resposta simples.", ("claro",)),
    Entry("plane", "noun", "avião", "The plane leaves at seven.",
          "O avião sai às sete."),
    Entry("right", "adjective", "certo", "You are right about the deadline.",
          "Você está certo sobre o prazo.", ("direito", "correto")),
    Entry("write", "verb", "escrever", "Write the summary in one paragraph.",
          "Escreva o resumo em um parágrafo."),
    Entry("meet", "verb", "encontrar", "Let us meet at ten.",
          "Vamos nos encontrar às dez.", ("conhecer",)),
    Entry("meat", "noun", "carne", "The meat was cold when it arrived.",
          "A carne estava fria quando chegou."),
    Entry("colour", "noun", "cor", "The colour of the button is wrong.",
          "A cor do botão está errada.", ("tom",)),
    Entry("color", "noun", "cor", "The color of the button is wrong.",
          "A cor do botão está errada.", ("tom",)),
)

CORPUS_TERMS = tuple(entry.term for entry in CORPUS)


def enrichment_payload(entry: Entry) -> dict[str, Any]:
    """The recorded A.8 answer of one corpus entry (a valid schema instance)."""
    return {
        "term_norm": lexicon.normalise_term(entry.term),
        "part_of_speech": entry.pos,
        "ipa": entry.ipa,
        "ipa_source": "cmudict" if entry.ipa else "none",
        "translation_main": entry.translation_main,
        "translations_accepted": list(entry.translations_accepted),
        "homophones": list(entry.homophones),
        "example_en": entry.example_en,
        "example_pt": entry.example_pt,
        "false_friend_note": entry.false_friend_note,
        "status": "ready",
        "suggestion": None,
        "reason": None,
    }


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
async def seed_words(session, terms: tuple[str, ...]) -> dict[str, Word]:
    """Create and enrich a subset of the corpus (one round trip per word)."""
    router = FakeRouter()
    entries = [entry for entry in CORPUS if entry.term in terms]
    for entry in entries:
        router.queue_structured(enrichment.ENRICHMENT_PROFILE, enrichment_payload(entry))
    words: dict[str, Word] = {}
    for entry in entries:
        created = await bank.create_word(session, USER, entry.term, publish=False)
        outcome = await enrichment.enrich_word(session, created.word.id, router=router)
        assert outcome.status == bank.STATUS_READY, (entry.term, outcome.reason)
        words[entry.term] = created.word
    await session.flush()
    return words


def a9_payload(word: Word, words: dict[str, Word]) -> dict[str, Any]:
    """A recorded A.9 answer: lexicon neighbours plus the traps of §4.5.

    The double deliberately proposes homophones, spelling variants and a correct
    translation as well, so the suite proves that the validator drops them.
    """
    current = lexicon.get_lexicon()
    listen: list[dict[str, Any]] = []
    translate: list[dict[str, Any]] = []
    listen_seen: set[str] = set()
    translate_seen: set[str] = set()

    def add_listen(text: str, kind: str, similarity: float) -> None:
        option = lexicon.normalise_term(text)
        if not option or option in listen_seen:
            return
        listen_seen.add(option)
        listen.append(
            {"option_text": option, "kind": kind, "similarity": similarity, "reason": None}
        )

    def add_translate(text: str, kind: str, similarity: float) -> None:
        option = str(text).strip()
        key = distractors.translation_norm(option)
        if not option or key in translate_seen:
            return
        translate_seen.add(key)
        translate.append(
            {"option_text": option, "kind": kind, "similarity": similarity, "reason": None}
        )

    # The traps go first: the validator has to drop them (they are what the suite
    # counts), and the schema caps the answer at 16 candidates per step.
    add_listen(word.term_norm, "user_bank", 1.0)
    for homophone in current.homophones(word.term_norm)[:3]:
        add_listen(homophone, "phonetic_neighbor", 1.0)
    if word.term_norm in {"colour", "color"}:
        other_spelling = "colour" if word.term_norm == "color" else "color"
        add_listen(other_spelling, "orthographic_neighbor", 0.9)
    for accepted in (word.translations_accepted or [])[:1]:
        add_translate(accepted, "semantic_neighbor", 0.8)
    trap = current.false_friend(word.term_norm)
    if trap is not None:
        add_translate(trap.pt_trap, "false_friend", 0.8)

    for neighbour, distance in current.phonetic_neighbours(word.term_norm, 4)[:10]:
        add_listen(neighbour, "phonetic_neighbor", max(0.2, 1.0 - distance / 6.0))
    for neighbour, distance in current.orthographic_neighbours(word.term_norm, 3)[:5]:
        add_listen(neighbour, "orthographic_neighbor", max(0.2, 1.0 - distance / 5.0))

    for other in CORPUS:
        if other.term == word.term_norm:
            continue
        add_translate(other.translation_main, "semantic_neighbor", 0.4)

    def three(options: list[dict[str, Any]]) -> list[str]:
        texts = [item["option_text"] for item in options][:3]
        while len(texts) < 3:
            texts.append(f"option-{len(texts) + 1}")
        return texts

    return {
        "term": word.term_norm,
        # The A.9 schema caps each list at 16 candidates.
        "listen_candidates": listen[:16],
        "translate_candidates": translate[:16],
        "sets": [
            {
                "step": "listen",
                "distractors": three(listen),
                "exactly_one_correct": True,
                "reason": "recorded fixture",
            },
            {
                "step": "translate",
                "distractors": three(translate),
                "exactly_one_correct": False,
                "reason": "the double flags one option as possibly correct",
            },
        ],
    }


class A9Router(FakeRouter):
    """``FakeRouter`` that also answers the A.9 schema from the local lexicon."""

    def __init__(self, words: dict[str, Word]) -> None:
        super().__init__()
        self.words = words
        self.calls: list[str] = []

    async def structured(
        self,
        profile: str,
        messages: Any,
        schema: dict[str, Any],
        *,
        schema_name: str = "output",
        session_id: str | None = None,
        max_retries: int = 1,
        **kwargs: Any,
    ) -> StructuredResult:
        if schema_name != distractors.SCHEMA_NAME:
            return await super().structured(
                profile,
                messages,
                schema,
                schema_name=schema_name,
                session_id=session_id,
                max_retries=max_retries,
                **kwargs,
            )
        request = json.loads(messages[1].content)
        term = request["term"]
        self.calls.append(term)
        payload = a9_payload(self.words[term], self.words)
        jsonschema.validate(payload, schema)
        return StructuredResult(
            data=payload,
            usage=Usage(
                provider="fake",
                model="fake/word_distractors",
                profile=profile,
                tokens_in=len(messages[1].content),
                tokens_out=len(json.dumps(payload)),
            ),
        )


# --------------------------------------------------------------------------- #
# Normalisation, idempotency and the status machine (bank.py)
# --------------------------------------------------------------------------- #
def test_term_norm_is_the_dedup_key() -> None:
    assert bank.term_norm("  The   Sea, ") == "the sea"
    assert bank.term_norm("Don’t!") == "don't"
    assert bank.term_norm("HELLO") == "hello"
    assert bank.term_norm("ice-cream.") == "ice-cream"
    assert bank.display_term("  The   Sea, ") == "The Sea,"


@pytest.mark.parametrize("bad", ["", "   ", "!!!", ".", "x" * 200])
def test_term_norm_rejects_unusable_terms(bad: str) -> None:
    with pytest.raises(bank.InvalidWordError):
        bank.term_norm(bad)


async def test_create_word_is_idempotent(session, bus) -> None:
    queue = bus.subscribe("word.created")
    first = await bank.create_word(session, USER, "Sea")
    second = await bank.create_word(session, USER, "  sea. ")
    third = await bank.create_word(session, USER, "SEA!")

    assert first.created is True
    assert second.created is False and third.created is False
    assert second.word.id == first.word.id == third.word.id
    total = await session.scalar(
        select(func.count()).select_from(Word).where(Word.user_id == USER)
    )
    assert total == 1
    assert (await session_refresh(session, first.word.id)).term == "Sea"
    published = _drain(queue)
    assert [envelope.payload["word_id"] for envelope in published] == [str(first.word.id)]


async def session_refresh(session, word_id):
    await session.flush()
    session.expire_all()
    word = await session.get(Word, word_id)
    assert word is not None
    return word


async def test_create_word_survives_a_lost_race(session, monkeypatch: pytest.MonkeyPatch) -> None:
    """A concurrent insert wins the unique constraint: the loser returns the winner."""
    original = bank.find_by_term
    calls = {"n": 0}

    async def racing_find(db_session, user_id, term):
        calls["n"] += 1
        if calls["n"] == 1:  # the pre-check misses; the INSERT hits the constraint
            return None
        return await original(db_session, user_id, term)

    monkeypatch.setattr(bank, "find_by_term", racing_find)
    winner = await bank.create_word(session, USER, "sea", publish=False)
    loser = await bank.create_word(session, USER, "Sea", publish=False)
    assert calls["n"] >= 2
    assert loser.created is False
    assert loser.word.id == winner.word.id
    count = await session.scalar(
        select(func.count()).select_from(Word).where(Word.user_id == USER)
    )
    assert count == 1


async def test_different_users_can_hold_the_same_term(session) -> None:
    mine = await bank.create_word(session, USER, "sea", publish=False)
    yours = await bank.create_word(session, OTHER_USER, "sea", publish=False)
    assert mine.word.id != yours.word.id


async def test_status_machine_allows_the_documented_moves() -> None:
    assert bank.can_transition("enriching", "ready")
    assert bank.can_transition("enriching", "needs_review")
    assert bank.can_transition("enriching", "error")
    assert bank.can_transition("enriching", "archived")
    assert bank.can_transition("needs_review", "ready")
    assert bank.can_transition("ready", "suspended")
    assert bank.can_transition("suspended", "ready")
    assert bank.can_transition("ready", "archived")
    assert not bank.can_transition("archived", "ready")
    assert not bank.can_transition("ready", "error")
    with pytest.raises(bank.InvalidTransitionError):
        bank.check_transition("archived", "ready")
    with pytest.raises(bank.InvalidWordError):
        bank.check_transition("ready", "bogus")


async def test_suspend_resume_and_archive(session) -> None:
    created = await bank.create_word(session, USER, "sea", publish=False)
    word = await bank.set_status(session, created.word.id, bank.STATUS_READY)
    word = await bank.suspend_word(session, word.id)
    assert word.status == bank.STATUS_SUSPENDED
    word = await bank.resume_word(session, word.id)
    assert word.status == bank.STATUS_READY
    word = await bank.archive_word(session, word.id)
    assert word.status == bank.STATUS_ARCHIVED
    with pytest.raises(bank.InvalidTransitionError):
        await bank.set_status(session, word.id, bank.STATUS_READY)


async def test_list_words_filters_and_paginates(session) -> None:
    for term in ("sea", "see", "ship"):
        created = await bank.create_word(session, USER, term, publish=False)
        await bank.set_status(session, created.word.id, bank.STATUS_READY)
    await bank.create_word(session, USER, "bat", publish=False)

    ready = await bank.list_words(session, USER, status=bank.STATUS_READY)
    assert {word.term for word in ready} == {"sea", "see", "ship"}
    page = await bank.list_words(session, USER, limit=2, offset=0)
    assert len(page) == 2
    assert await bank.list_words(session, OTHER_USER) == []
    hits = await bank.list_words(session, USER, query="se")
    assert {word.term for word in hits} == {"sea", "see"}
    with pytest.raises(bank.InvalidWordError):
        await bank.list_words(session, USER, status="bogus")
    with pytest.raises(bank.InvalidWordError):
        await bank.list_words(session, USER, limit=0)


async def test_archived_words_are_hidden_by_default(session) -> None:
    created = await bank.create_word(session, USER, "sea", publish=False)
    await bank.archive_word(session, created.word.id)
    assert await bank.list_words(session, USER) == []
    assert len(await bank.list_words(session, USER, include_archived=True)) == 1


async def test_update_word_edits_and_resets_the_status(session) -> None:
    created = await bank.create_word(session, USER, "sea", publish=False)
    await bank.set_status(session, created.word.id, bank.STATUS_READY)
    word = await bank.update_word(session, created.word.id, translation_main="oceano")
    assert word.translation_main == "oceano"
    assert word.status == bank.STATUS_READY
    word = await bank.update_word(session, created.word.id, term="seas")
    assert word.term == "seas"
    assert word.status == bank.STATUS_ENRICHING
    assert word.translation_main is None  # the old enrichment described "sea"
    assert word.translations_accepted == []

    await bank.create_word(session, USER, "ship", publish=False)
    with pytest.raises(bank.InvalidWordError):
        await bank.update_word(session, created.word.id, term="ship")
    with pytest.raises(bank.InvalidTransitionError):
        await bank.update_word(session, created.word.id, status=bank.STATUS_SUSPENDED)
    with pytest.raises(bank.InvalidWordError):
        await bank.create_word(session, USER, "sea", source="bogus")


async def test_events_are_declared_in_the_contract() -> None:
    from app.ext.events.bus import EventCatalog

    catalog = EventCatalog.load()
    assert catalog.get("word.created").consumers == ("word_enrichment",)
    assert catalog.get("word.enriched").consumers == ("words_audio", "word_distractors")
    assert catalog.get("word.ready").consumers == ("sse",)


# --------------------------------------------------------------------------- #
# Lexicon (content/lexicon)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("sea", "/siː/"),
        ("see", "/siː/"),
        ("sheep", "/ʃiːp/"),
        ("ship", "/ʃɪp/"),
        ("bat", "/bæt/"),
        ("bet", "/bɛt/"),
        ("actually", "/ˈæktʃuːəli/"),
        ("pretend", "/pɹiˈtɛnd/"),
        ("push", "/pʊʃ/"),
        ("read", "/ɹɛd/"),
        ("wood", "/wʊd/"),
        ("steal", "/stiːl/"),
        ("blorple", None),
    ],
)
def test_ipa_for_ships_the_expected_pronunciation(term: str, expected: str | None) -> None:
    if expected is None:
        assert lexicon.ipa_for(term) is None
    else:
        assert lexicon.ipa_for(term) == expected


def test_lexicon_covers_the_whole_corpus() -> None:
    missing = [term for term in CORPUS_TERMS if lexicon.ipa_for(term) is None]
    assert missing == []


@pytest.mark.parametrize(
    ("term", "homophone"),
    [
        ("sea", "see"),
        ("see", "sea"),
        ("read", "red"),
        ("read", "reed"),
        ("wood", "would"),
        ("plain", "plane"),
        ("right", "write"),
        ("meet", "meat"),
        ("steal", "steel"),
        ("hour", "our"),
        ("weather", "whether"),
        ("piece", "peace"),
    ],
)
def test_homophones_are_detected_by_sound(term: str, homophone: str) -> None:
    assert homophone in lexicon.homophones(term)
    assert term not in lexicon.homophones(term)


def test_minimal_pairs_are_one_phoneme_apart() -> None:
    assert lexicon.ipa_distance(lexicon.ipa_for("ship") or "", lexicon.ipa_for("sheep") or "") == 1
    assert lexicon.ipa_distance(lexicon.ipa_for("bat") or "", lexicon.ipa_for("bet") or "") == 1
    assert lexicon.ipa_distance(lexicon.ipa_for("sea") or "", lexicon.ipa_for("see") or "") == 0
    assert lexicon.ipa_distance(lexicon.ipa_for("sea") or "", lexicon.ipa_for("ship") or "") > 2


def test_phonetic_neighbours_include_the_minimal_pair() -> None:
    neighbours = dict(lexicon.phonetic_neighbours("ship", 2))
    assert neighbours["sheep"] == 1
    assert neighbours["chip"] == 1
    assert "sea" not in neighbours


def test_orthographic_neighbours_include_the_spelling_trap() -> None:
    neighbours = dict(lexicon.orthographic_neighbours("colour", 2))
    assert neighbours["color"] == 1
    assert "sea" not in neighbours


@pytest.mark.parametrize(
    ("term", "expected"),
    [("sea", 1), ("see", 1), ("bat", 2), ("pretend", 3), ("zenith", None), ("recieve", None)],
)
def test_frequency_bands(term: str, expected: int | None) -> None:
    assert lexicon.frequency_band(term) == expected


def test_false_friends_are_curated_for_the_traps() -> None:
    for term, trap in (
        ("actually", "atualmente"),
        ("pretend", "pretender"),
        ("push", "puxar"),
    ):
        entry = lexicon.false_friend(term)
        assert entry is not None
        assert entry.pt_trap == trap
        assert entry.note_pt
    assert lexicon.false_friend("sea") is None


def test_lexicon_data_files_carry_their_provenance() -> None:
    cmudict = (REPO_ROOT / lexicon.CMUDICT_PATH).read_text(encoding="utf-8")
    frequency = (REPO_ROOT / lexicon.FREQUENCY_PATH).read_text(encoding="utf-8")
    false_friends = (REPO_ROOT / lexicon.FALSE_FRIENDS_PATH).read_text(encoding="utf-8")
    assert "CMUdict" in cmudict and "BSD-2-Clause" in cmudict
    assert "THIRD_PARTY_NOTICES.txt" in cmudict
    assert "wordfreq" in frequency
    assert "Apache-2.0" in frequency and "CC-BY-SA-4.0" in frequency
    assert "K1 §2" in false_friends and "AGPL-3.0" in false_friends


# --------------------------------------------------------------------------- #
# Enrichment (prompt A.8)
# --------------------------------------------------------------------------- #
async def test_enrichment_writes_the_row_and_publishes(session, bus) -> None:
    queue = bus.subscribe("word.enriched")
    router = FakeRouter()
    sea = next(entry for entry in CORPUS if entry.term == "sea")
    router.queue_structured(enrichment.ENRICHMENT_PROFILE, enrichment_payload(sea))
    created = await bank.create_word(session, USER, "Sea", publish=False)

    outcome = await enrichment.enrich_word(session, created.word.id, router=router)

    assert outcome.status == bank.STATUS_READY
    assert outcome.published is True
    word = await session_refresh(session, created.word.id)
    assert word.status == bank.STATUS_READY
    assert word.term == "Sea" and word.term_norm == "sea"
    assert word.pos == "noun"
    assert word.ipa == "/siː/"
    assert word.translation_main == "mar"
    assert word.translations_accepted == ["oceano"]
    assert "see" in word.homophones
    assert word.example_en and word.example_pt and word.false_friend_note is None
    published = _drain(queue)
    assert [envelope.payload["word_id"] for envelope in published] == [str(word.id)]


async def test_enrichment_prefers_the_dictionary_pronunciation(session) -> None:
    router = FakeRouter()
    sea = next(entry for entry in CORPUS if entry.term == "sea")
    payload = enrichment_payload(sea) | {"ipa": "/seɪ/", "ipa_source": "model"}
    router.queue_structured(enrichment.ENRICHMENT_PROFILE, payload)
    created = await bank.create_word(session, USER, "sea", publish=False)
    await enrichment.enrich_word(session, created.word.id, router=router)
    assert (await session_refresh(session, created.word.id)).ipa == "/siː/"

    live = next(entry for entry in CORPUS if entry.term == "live")
    router.queue_structured(enrichment.ENRICHMENT_PROFILE, enrichment_payload(live))
    created = await bank.create_word(session, USER, "live", publish=False)
    outcome = await enrichment.enrich_word(session, created.word.id, router=router)
    word = await session_refresh(session, created.word.id)
    assert word.ipa == "/lɪv/"  # the verb, not the adjective /laɪv/
    assert outcome.ipa_source == "cmudict"


async def test_misspelling_becomes_needs_review_with_a_known_suggestion(session, bus) -> None:
    queue = bus.subscribe("word.enriched")
    router = FakeRouter()
    router.queue_structured(
        enrichment.ENRICHMENT_PROFILE,
        {
            "term_norm": "receive",
            "part_of_speech": "verb",
            "ipa": None,
            "ipa_source": "none",
            "translation_main": None,
            "translations_accepted": [],
            "homophones": [],
            "example_en": None,
            "example_pt": None,
            "false_friend_note": None,
            "status": "needs_review",
            "suggestion": "receive",
            "reason": "Misspelling: i before e except after c.",
        },
    )
    created = await bank.create_word(session, USER, "recieve", publish=False)

    outcome = await enrichment.enrich_word(session, created.word.id, router=router)

    assert outcome.status == bank.STATUS_NEEDS_REVIEW
    assert outcome.suggestion == "receive"
    assert outcome.published is False
    word = await session_refresh(session, created.word.id)
    assert word.term == "recieve"  # never rewritten
    assert word.status == bank.STATUS_NEEDS_REVIEW
    assert word.translation_main is None
    assert _drain(queue) == []


async def test_invented_suggestion_is_dropped(session) -> None:
    router = FakeRouter()
    payload = {
        "term_norm": "recieve",
        "part_of_speech": "verb",
        "ipa": None,
        "ipa_source": "none",
        "translation_main": None,
        "translations_accepted": [],
        "homophones": [],
        "example_en": None,
        "example_pt": None,
        "false_friend_note": None,
        "status": "needs_review",
        "suggestion": "receeve",
        "reason": "looks odd",
    }
    router.queue_structured(enrichment.ENRICHMENT_PROFILE, payload)
    created = await bank.create_word(session, USER, "recieve", publish=False)
    outcome = await enrichment.enrich_word(session, created.word.id, router=router)
    assert outcome.suggestion is None  # the lexicon cannot confirm it
    assert outcome.status == bank.STATUS_NEEDS_REVIEW


async def test_model_spelling_disagreement_goes_to_review(session) -> None:
    router = FakeRouter()
    router.queue_structured(
        enrichment.ENRICHMENT_PROFILE,
        {
            "term_norm": "see",
            "part_of_speech": "verb",
            "ipa": None,
            "ipa_source": "cmudict",
            "translation_main": "ver",
            "translations_accepted": [],
            "homophones": [],
            "example_en": "I can see the deadline slipping.",
            "example_pt": "Consigo ver o prazo escorregando.",
            "false_friend_note": None,
            "status": "ready",
            "suggestion": None,
            "reason": None,
        },
    )
    created = await bank.create_word(session, USER, "sce", publish=False)
    outcome = await enrichment.enrich_word(session, created.word.id, router=router)
    assert outcome.status == bank.STATUS_NEEDS_REVIEW
    assert outcome.suggestion == "see"


async def test_enrichment_is_idempotent_and_records_usage(session, bus) -> None:
    router = FakeRouter()
    sea = next(entry for entry in CORPUS if entry.term == "sea")
    router.queue_structured(enrichment.ENRICHMENT_PROFILE, enrichment_payload(sea))
    created = await bank.create_word(session, USER, "sea", publish=False)

    first = await enrichment.enrich_word(session, created.word.id, router=router)
    second = await enrichment.enrich_word(session, created.word.id, router=router)

    assert first.status == second.status == bank.STATUS_READY
    assert len(router.prompts) == 1  # the second delivery did not call the model
    rows = (
        await session.execute(
            select(ProviderUsage).where(ProviderUsage.profile == enrichment.ENRICHMENT_PROFILE)
        )
    ).scalars().all()
    assert rows, "the A.8 call must reach ep.provider_usage"
    assert {row.meta["stage"] for row in rows} == {"word_enrichment"}
    assert all(row.meta["word_id"] == str(created.word.id) for row in rows)
    assert all(len(row.meta.get("term_sha256", "")) == 16 for row in rows)


async def test_provider_failure_marks_the_word_as_error(session) -> None:
    router = FakeRouter()
    router.queue_failure(enrichment.ENRICHMENT_PROFILE, RuntimeError("provider down"))
    created = await bank.create_word(session, USER, "sea", publish=False)
    outcome = await enrichment.enrich_word(session, created.word.id, router=router)
    assert outcome.status == bank.STATUS_ERROR
    assert "provider down" in (outcome.reason or "")
    assert (await session_refresh(session, created.word.id)).status == bank.STATUS_ERROR


async def test_invalid_model_answer_marks_the_word_as_error(session) -> None:
    class BrokenRouter:
        """An adapter that ignores the schema (the worker must still protect the row)."""

        async def structured(self, profile, messages, schema, **kwargs: Any):
            return StructuredResult(
                data={"term_norm": "sea"},
                usage=Usage(provider="fake", model="fake/broken", profile=profile),
            )

    created = await bank.create_word(session, USER, "sea", publish=False)
    outcome = await enrichment.enrich_word(session, created.word.id, router=BrokenRouter())
    assert outcome.status == bank.STATUS_ERROR
    assert "does not match" in (outcome.reason or "")
    word = await session_refresh(session, created.word.id)
    assert word.status == bank.STATUS_ERROR
    assert word.ipa is None


def test_payload_validation_rejects_a_broken_answer() -> None:
    payload = enrichment_payload(CORPUS[0])
    enrichment.validate_payload(payload)
    with pytest.raises(enrichment.EnrichmentError):
        enrichment.validate_payload(payload | {"extra_field": 1})
    with pytest.raises(enrichment.EnrichmentError):
        enrichment.validate_payload(payload | {"status": "needs_review"})


def test_messages_carry_the_canonical_prompt_and_the_lexicon() -> None:
    word = Word(term="live", term_norm="live")
    messages = enrichment.build_messages(word)
    assert messages[0].content == ext_config.read_prompt(enrichment.PROMPT_NAME).strip()
    request = json.loads(messages[1].content)
    assert request["term"] == "live"
    assert request["lexicon"]["ipa_variants"] == ["/laɪv/", "/lɪv/"]
    assert request["lexicon"]["source"] == "cmudict"


# --------------------------------------------------------------------------- #
# Distractors: pure validation rules (prompt A.9)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("color", "colour", True),
        ("centre", "center", True),
        ("grey", "gray", True),
        ("organise", "organize", True),
        ("travelling", "traveling", True),
        ("defence", "defense", True),
        ("four", "for", False),
        ("ship", "sheep", False),
        ("sea", "see", False),
        ("color", "color", False),
    ],
)
def test_spelling_variant_rule(left: str, right: str, expected: bool) -> None:
    assert distractors.spelling_variant(left, right) is expected
    assert distractors.spelling_variant(right, left) is expected


@pytest.mark.parametrize(
    ("term", "option", "reason"),
    [
        ("sea", "see", "homophone"),
        ("wood", "would", "homophone"),
        ("read", "red", "homophone"),
        ("read", "reed", "homophone"),
        ("plain", "plane", "homophone"),
        ("colour", "color", "variant"),
        ("sea", "sea", "target"),
    ],
)
def test_listen_validation_rejects_unusable_options(term: str, option: str, reason: str) -> None:
    word = _word(term)
    result = distractors.validate_listen_option(word, option)
    assert not result.ok, reason
    assert result.reason


@pytest.mark.parametrize("option", ["seat", "seed", "say", "saw"])
def test_listen_validation_keeps_sound_alike_words(option: str) -> None:
    assert distractors.validate_listen_option(_word("sea"), option).ok


@pytest.mark.parametrize(
    "option",
    ["mar", "Mar", " o mar ", "Oceano", " oceano ", "OCEANO"],
)
def test_translate_validation_rejects_accepted_translations(option: str) -> None:
    word = _word("sea", translations_accepted=("oceano",))
    assert not distractors.validate_translate_option(word, option).ok


@pytest.mark.parametrize("option", ["sede", "semente", "maré"])
def test_translate_validation_keeps_plausible_options(option: str) -> None:
    word = _word("sea", translations_accepted=("oceano",))
    assert distractors.validate_translate_option(word, option).ok


def test_translation_norm_drops_articles_and_spacing() -> None:
    assert distractors.translation_norm(" O  mar. ") == "mar"
    assert distractors.translation_norm("a casa") == "casa"
    assert distractors.translation_norm("avó") != distractors.translation_norm("avo")


@pytest.mark.parametrize(
    ("options", "ok"),
    [
        (["sea", "seat", "seed", "say"], True),
        (["sea", "seat", "seed", "see"], False),  # homophone
        (["sea", "seat", "seed", "sea "], False),  # duplicate
        (["sea", "seat", "seed"], False),  # wrong size
        (["seat", "seed", "say", "saw"], False),  # no correct option
    ],
)
def test_validate_listen_set(options: list[str], ok: bool) -> None:
    validation = distractors.validate_set(distractors.STEP_LISTEN, _word("sea"), options)
    assert validation.ok is ok
    assert validation.correct_option == "sea"


@pytest.mark.parametrize(
    ("options", "ok"),
    [
        (["mar", "sede", "semente", "maré"], True),
        (["mar", "oceano", "semente", "maré"], False),  # accepted translation
        (["mar", "sede", "semente", "Mar"], False),  # duplicate after normalisation
        (["mar", "sede"], False),
        (["sede", "semente", "maré", "sede "], False),
    ],
)
def test_validate_translate_set(options: list[str], ok: bool) -> None:
    word = _word("sea", translations_accepted=("oceano",))
    validation = distractors.validate_set(distractors.STEP_TRANSLATE, word, options)
    assert validation.ok is ok
    assert validation.correct_option == "mar"


def test_selection_is_deterministic_with_a_seed() -> None:
    word = _word("sea")
    candidates = [
        distractors.Candidate("seat", "minimal_pair", 0.5),
        distractors.Candidate("seed", "phonetic_neighbor", 0.7),
        distractors.Candidate("say", "phonetic_neighbor", 0.5),
        distractors.Candidate("saw", "orthographic_neighbor", 0.4),
        distractors.Candidate("see", "phonetic_neighbor", 1.0),  # homophone: never selected
        distractors.Candidate("sea", "user_bank", 1.0),  # the target itself
    ]
    first, validation = distractors.select_distractors(
        distractors.STEP_LISTEN, word, candidates, count=3, seed=7
    )
    second, _ = distractors.select_distractors(
        distractors.STEP_LISTEN, word, candidates, count=3, seed=7
    )
    assert [candidate.option_text for candidate in first] == [
        candidate.option_text for candidate in second
    ]
    assert "see" not in {candidate.option_text for candidate in first}
    assert "sea" not in {candidate.option_text for candidate in first}
    assert validation.ok


def test_config_comes_from_flags_and_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    config = distractors.load_config()
    flags = ext_config.flags()["word_game"]
    assert config.options_per_step == flags["options_per_step"] == 4
    assert config.pool_size == flags["distractors"]["pool_size"] == 8
    assert config.listen_max_ipa_edit == flags["distractors"]["listen_max_ipa_edit"] == 2
    assert config.distractors_per_set == 3
    assert config.drop_after_ambiguous_reports == 2

    broken = dict(ext_config.flags())
    broken["word_game"] = {"options_per_step": 4, "distractors": {}}
    with monkeypatch.context() as scoped:
        scoped.setattr(ext_config, "flags", lambda: broken)
        with pytest.raises(distractors.DistractorConfigError):
            distractors.load_config()


def test_minimal_pairs_are_indexed_for_the_listen_step() -> None:
    partners = distractors.minimal_pair_partners()
    assert "sheep" in partners["ship"]
    assert "ship" in partners["sheep"]
    assert "bad" in partners["bed"]
    assert "bed" in partners["bad"]
    assert all(isinstance(partner, str) for values in partners.values() for partner in values)


# --------------------------------------------------------------------------- #
# Distractors: the pipeline over a few words
# --------------------------------------------------------------------------- #
async def test_generate_distractors_stores_a_validated_pool(session, bus) -> None:
    words = await seed_words(session, ("sea", "seat", "seed", "see"))
    queue = bus.subscribe("word.ready")
    word = words["sea"]
    result = await distractors.generate_distractors(
        session, word.id, router=A9Router(words), seed=11, ask_model=True, force_model=True
    )

    assert result.ready is True
    assert len(result.listen.candidates) >= 8
    assert len(result.translate.candidates) >= 8
    assert [candidate.option_text for candidate in result.listen.selected] != []
    assert len(result.listen.selected) == 3
    assert len(result.translate.selected) == 3
    assert result.listen.validation.ok and result.translate.validation.ok
    assert result.published is True
    assert [envelope.payload["word_id"] for envelope in _drain(queue)] == [str(word.id)]

    rows = (
        await session.execute(
            select(WordDistractor).where(WordDistractor.word_id == word.id)
        )
    ).scalars().all()
    assert {row.step for row in rows} == {"listen", "translate"}
    assert all(row.validated for row in rows)
    assert all(row.kind in distractors.KINDS for row in rows)
    assert all(0.0 <= float(row.similarity or 0) <= 1.0 for row in rows)
    assert {row.step for row in rows if row.kind == "distractor_translation"} <= {"translate"}


async def test_generate_distractors_rejects_wrong_status_and_missing_translation(session) -> None:
    created = await bank.create_word(session, USER, "sea", publish=False)
    with pytest.raises(distractors.DistractorError):
        await distractors.generate_distractors(session, created.word.id, ask_model=False)

    await bank.set_status(session, created.word.id, bank.STATUS_READY)
    with pytest.raises(distractors.DistractorError):
        await distractors.generate_distractors(session, created.word.id, ask_model=False)


async def test_false_friends_become_translate_distractors(session) -> None:
    terms = ("actually", "pretend", "push", "still", "look", "meet", "plane", "cheap")
    words = await seed_words(session, terms)
    router = A9Router(words)
    for term, trap in (("actually", "atualmente"), ("pretend", "pretender"), ("push", "puxar")):
        result = await distractors.generate_distractors(
            session, words[term].id, router=router, seed=3, ask_model=True, force_model=True
        )
        options = list(result.translate.validation.options)
        assert trap in options
        assert result.translate.validation.ok


async def test_homophones_and_variants_never_reach_the_listen_pool(session) -> None:
    words = await seed_words(session, ("sea", "see", "wood", "would", "colour", "color", "bat"))
    router = A9Router(words)
    for term, forbidden in (
        ("sea", "see"),
        ("wood", "would"),
        ("colour", "color"),
    ):
        result = await distractors.generate_distractors(
            session, words[term].id, router=router, seed=5, ask_model=True, force_model=True
        )
        pool = {candidate.option_text for candidate in result.listen.candidates}
        assert forbidden not in pool, term
        assert all(
            distractors.validate_listen_option(words[term], option).ok for option in pool
        )
        assert result.listen.validation.ok


async def test_seed_changes_the_selected_trio_but_not_the_rules(session) -> None:
    words = await seed_words(session, ("sea", "seat", "seed", "see", "say", "saw"))
    first = await distractors.generate_distractors(session, words["sea"].id, seed=1, ask_model=False)
    second = await distractors.generate_distractors(session, words["sea"].id, seed=2, ask_model=False)
    third = await distractors.generate_distractors(session, words["sea"].id, seed=1, ask_model=False)
    assert [c.option_text for c in third.listen.selected] == [
        c.option_text for c in first.listen.selected
    ]
    assert first.listen.validation.ok and second.listen.validation.ok
    for candidate in [*first.listen.selected, *second.listen.selected]:
        assert distractors.validate_listen_option(words["sea"], candidate.option_text).ok


def _word(
    term: str,
    *,
    translations_accepted: tuple[str, ...] = (),
    translation_main: str | None = None,
) -> Word:
    """An unsaved ``ep.words`` row for the pure-function tests."""
    entry = next((row for row in CORPUS if row.term == term), None)
    return Word(
        id=uuid.uuid4(),
        term=term,
        term_norm=lexicon.normalise_term(term),
        translation_main=translation_main
        or (entry.translation_main if entry else f"translations-of-{term}"),
        translations_accepted=list(translations_accepted),
        homophones=list(entry.homophones if entry else ()),
        status=bank.STATUS_READY,
        source="manual",
    )


def _drain(queue: Any) -> list[Any]:
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


# --------------------------------------------------------------------------- #
# The whole corpus: the T3.6 acceptance criteria (63 real words)
# --------------------------------------------------------------------------- #
async def test_corpus_gets_valid_sets_and_zero_ambiguous_options(session, bus) -> None:
    ready_queue = bus.subscribe("word.ready")
    enriched_queue = bus.subscribe("word.enriched")

    router = FakeRouter()
    for entry in CORPUS:
        router.queue_structured(enrichment.ENRICHMENT_PROFILE, enrichment_payload(entry))
    words: dict[str, Word] = {}
    for entry in CORPUS:
        created = await bank.create_word(session, USER, entry.term, publish=False)
        outcome = await enrichment.enrich_word(session, created.word.id, router=router)
        assert outcome.status == bank.STATUS_READY, (entry.term, outcome.reason)
        words[entry.term] = created.word
    await session.flush()
    assert len(words) == len(CORPUS) == 63
    assert len(_drain(enriched_queue)) == 63

    a9 = A9Router(words)
    results: dict[str, distractors.DistractorResult] = {}
    for entry in CORPUS:
        results[entry.term] = await distractors.generate_distractors(
            session, words[entry.term].id, router=a9, seed=42, ask_model=True, force_model=True
        )
    await session.flush()

    incomplete: list[str] = []
    wrong_sets: list[str] = []
    stats: dict[str, int] = {}
    for entry in CORPUS:
        result = results[entry.term]
        word = words[entry.term]
        if not (
            result.ready
            and len(result.listen.candidates) >= 8
            and len(result.translate.candidates) >= 8
            and len(result.listen.selected) == 3
            and len(result.translate.selected) == 3
        ):
            incomplete.append(entry.term)
            continue
        for step, pool in (("listen", result.listen), ("translate", result.translate)):
            correct = word.term if step == "listen" else (word.translation_main or "")
            options = [correct, *(candidate.option_text for candidate in pool.selected)]
            validation = distractors.validate_set(step, word, options)
            if not validation.ok:
                wrong_sets.append(f"{entry.term}:{step}: {validation.reason}")
        for key, value in result.stats.items():
            stats[key] = stats.get(key, 0) + value

    assert incomplete == [], f"words without a complete pool: {incomplete}"
    assert wrong_sets == [], f"sets that are not one-correct-answer: {wrong_sets}"
    assert len(_drain(ready_queue)) == 63

    # The rules, checked directly against what was stored.
    rows = (
        await session.execute(select(WordDistractor).where(WordDistractor.step == "listen"))
    ).scalars().all()
    listen_bad = [
        row.option_text
        for row in rows
        if not distractors.validate_listen_option(
            words_by_id(words, row.word_id), row.option_text
        ).ok
    ]
    assert listen_bad == [], f"homophones/variants reached the listen pool: {listen_bad}"

    translate_rows = (
        await session.execute(select(WordDistractor).where(WordDistractor.step == "translate"))
    ).scalars().all()
    translate_bad = [
        row.option_text
        for row in translate_rows
        if not distractors.validate_translate_option(
            words_by_id(words, row.word_id), row.option_text
        ).ok
    ]
    assert translate_bad == [], f"accepted translations reached the pool: {translate_bad}"

    # Non-vacuity: the traps really were proposed and really were rejected.
    assert stats.get("model_candidates", 0) >= 63
    assert stats.get("model_rejected_homophone_or_variant", 0) >= 10
    assert stats.get("model_rejected_accepted_translation", 0) >= 20

    # Every word got a usage row for the A.9 call it needed.
    usage_rows = (await session.execute(select(ProviderUsage))).scalars().all()
    distractor_usage = [
        row for row in usage_rows if (row.meta or {}).get("stage") == "word_distractors"
    ]
    assert len({row.meta["word_id"] for row in distractor_usage}) == 63


def words_by_id(words: dict[str, Word], word_id: Any) -> Word:
    for word in words.values():
        if word.id == word_id:
            return word
    raise AssertionError(f"unknown word id {word_id}")


async def test_trap_words_keep_their_pedagogical_distractors(session) -> None:
    words = await seed_words(
        session,
        ("bat", "bet", "bad", "bed", "sea", "see", "actually", "pretend", "push", "look", "still"),
    )
    router = A9Router(words)
    bat = await distractors.generate_distractors(session, words["bat"].id, router=router, seed=8)
    listen_pool = {candidate.option_text for candidate in bat.listen.candidates}
    assert {"bet", "bad", "bed"} & listen_pool, listen_pool
    assert bat.listen.validation.ok

    result = await distractors.generate_distractors(session, words["push"].id, ask_model=False)
    assert "puxar" in result.translate.validation.options
    assert result.translate.validation.ok


# --------------------------------------------------------------------------- #
# HTTP surface (thin: the auth seam lands with T3.3)
# --------------------------------------------------------------------------- #
def test_router_exposes_the_three_documented_routes() -> None:
    from app.ext.api import words as words_api

    routes = {(route.path, tuple(sorted(route.methods or ()))) for route in words_api.router.routes}
    assert ("/words", ("GET",)) in routes
    assert ("/words", ("POST",)) in routes
    assert ("/words/{word_id}", ("PATCH",)) in routes


def test_request_bodies_are_strict() -> None:
    from app.ext.api import words as words_api

    with pytest.raises(ValueError):
        words_api.WordCreate(term="sea", unexpected=1)  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        words_api.WordCreate(term="")
    assert words_api.WordCreate(term="sea").source == "manual"
    assert words_api.WordPatch(status="suspended").status == "suspended"


async def test_endpoints_answer_401_without_the_jwt_seam() -> None:
    import httpx
    from fastapi import FastAPI

    from app.ext.api import PUBLIC_PREFIX, build_router

    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("words",)))
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        missing = await client.post("/api/ext/words", json={"term": "sea"})
        unknown = await client.get("/api/ext/words", headers={"Authorization": "Bearer x"})
    assert missing.status_code == 401
    assert unknown.status_code == 401  # real JWT validation (T3.3/issue #16)


async def test_http_crud_roundtrip(session, bus, monkeypatch: pytest.MonkeyPatch) -> None:
    """The three routes work end to end once the auth dependency answers a user."""
    from contextlib import asynccontextmanager

    import httpx
    from fastapi import FastAPI

    from app.ext.api import PUBLIC_PREFIX, build_router
    from app.ext.api import words as words_api
    from app.ext.api.deps import CurrentUser, current_user

    @asynccontextmanager
    async def scope():
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(words_api, "session_scope", scope)
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("words",)))
    application.dependency_overrides[current_user] = lambda: CurrentUser(id=USER)
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/api/ext/words", json={"term": "Sea"})
        again = await client.post("/api/ext/words", json={"term": "  sea. "})
        listed = await client.get("/api/ext/words", params={"status": "enriching"})
        word_id = created.json()["word"]["id"]
        patched = await client.patch(f"/api/ext/words/{word_id}", json={"status": "ready"})
        invalid = await client.post("/api/ext/words", json={"term": "!!!"})
        missing = await client.patch(
            "/api/ext/words/00000000-0000-0000-0000-000000000000", json={"status": "ready"}
        )

    assert created.status_code == 201
    assert created.json()["created"] is True
    assert again.status_code == 201
    assert again.json()["created"] is False
    assert again.json()["word"]["id"] == word_id
    assert listed.status_code == 200
    assert listed.json()["count"] == 1
    assert patched.status_code == 200
    assert patched.json()["status"] == "ready"
    assert invalid.status_code == 422
    assert missing.status_code == 404


def test_word_out_projects_the_row() -> None:
    from app.ext.api import words as words_api

    word = _word("sea")
    payload = words_api.WordOut.from_word(word)
    assert payload.term_norm == "sea"
    assert payload.translation_main == "mar"
    assert payload.status == bank.STATUS_READY
