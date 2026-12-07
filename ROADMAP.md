# ROADMAP — Capi Languages · Sistema BYOK de Domínio Oral em Inglês (B2 → C1/C2)

> **Fonte única de verdade.** Este arquivo é o único documento do projeto. Ele reúne:
> - o plano;
> - a arquitetura de código;
> - a paralelização dos agentes;
> - os registros vivos preenchidos durante a execução;
> - a base de conhecimento completa: o texto integral dos dois relatórios de pesquisa que deram origem ao projeto, com os dados dos 8 gráficos transcritos em tabelas.
>
> Nenhum outro markdown de apoio existe ou deve ser criado (§0.1).
>
> **Criado em:** 01/12/2026 · **Horizonte:** 12 semanas de engenharia (Ondas 0–9), com a rotina de estudo começando no Dia 1.
> **Para quem:** um aprendiz brasileiro B2 que quer (1) conversar por voz, (2) ter cards e (3) transformar cada conversa em insights → cards → atividades e (4) treinar vocabulário num minigame de escuta com o próprio banco de palavras, até chegar ao C1.
> **Precedência em caso de conflito:** Parte II (sobretudo §R1 Verificação e §R3 Decisões) > Parte I (Plano) > Parte III (Base de conhecimento). A Parte III é evidência e histórico, não plano.
>
> **Identidade (06/12/2026):** o produto e o repositório chamam-se **Capi Languages** e o tutor de voz é a **Capi**. O projeto é um derivado independente do FreeLingo (`artcc/freelingo`, AGPL-3.0): a licença e a atribuição originais permanecem, mas **não há remote `upstream` nem sincronização automática** (ADR-067). Neste documento, "FreeLingo" refere-se sempre à base técnica histórica — os registos das §R1–§R5 mantêm os nomes da altura em que foram escritos.

## Sumário

**[Parte I — Plano](#parte-i--plano)**
- [0. Como usar este roadmap (e a política de fonte única)](#0-como-usar-este-roadmap)
- [1. Objetivo, requisitos e princípios](#1-objetivo-requisitos-e-princípios)
- [2. Decisões de arquitetura (inclui o app a ser clonado)](#2-decisões-de-arquitetura)
- [3. Arquitetura de código](#3-arquitetura-de-código)
- [4. O ciclo de insights: conversa → cards + atividades](#4-o-ciclo-de-insights-conversa--cards--atividades)
- [5. O DAG: grafo, tabela de tarefas e calendário](#5-o-dag)
- [6. Paralelização de agentes](#6-paralelização-de-agentes)
- [7. Tarefas por onda (critérios de aceite + prompt de cada agente)](#7-tarefas-por-onda)
- [8. Trilha humana (você)](#8-trilha-humana-você)
- [9. Métricas de sucesso](#9-métricas-de-sucesso)
- [10. Riscos e armadilhas](#10-riscos-e-armadilhas)

**[Parte II — Registros vivos](#parte-ii--registros-vivos)** (preenchidos pelos agentes e por você)
- R1 Verificação de premissas
- R2 Mapa do código real
- R3 Decisões (ADRs)
- R4 Medições e avaliações
- R5 Registro de execução
- R6 Operação
- R7 Metas e baseline

**[Apêndice A — Prompts de runtime (canônicos)](#apêndice-a--prompts-de-runtime-agentes-dentro-do-app)**

**[Parte III — Base de conhecimento](#parte-iii--base-de-conhecimento)** (conteúdo integral dos relatórios)
- K1 · *A Arquitetura do Domínio Oral em Inglês*: pedagogia, evidências, interferência PB→EN, tutores de IA, open source, serviços, custos.
- K2 · *Arquitetura BYOK e Roadmap*: auditoria de projetos, stack Dual-Key, CAPT, ciclo FSRS, fases, armadilhas.

---

# Parte I — Plano

## 0. Como usar este roadmap

### 0.1 Política de fonte única

- **Este arquivo é a única documentação do projeto.** Plano, arquitetura, contratos, decisões, medições, operação e a pesquisa de base estão aqui. Os dois relatórios originais foram incorporados na íntegra na Parte III e removidos do repositório.
- **Agentes não criam arquivos `.md`.** O que seria documentação vai para a seção do ROADMAP indicada na sua linha da [matriz de posse (§6.3)](#63-matriz-de-posse-de-arquivos-e-seções). A escrita fica sempre entre os marcadores `<!-- BEGIN:<id> -->` e `<!-- END:<id> -->` daquela seção.
- **Artefatos de máquina são permitidos** (código, YAML, JSON, SQL, `.txt`), porque *implementam* o que este arquivo define.
  - Cada bloco precedido de `<!-- canonical: caminho -->` **é** a fonte do arquivo naquele caminho.
  - O script `scripts/roadmap_sync.py` gera esses arquivos, e o CI falha se eles divergirem do ROADMAP (§3.8).
- **Markdowns que vêm do upstream do FreeLingo** (README, specs) ficam intocados para não quebrar merges. Eles **não** são fonte de verdade deste projeto: o que importar deles é resumido em §R2.
- **Precedência:** §R1 e §R3 > Parte I > Parte III.

### 0.2 Como executar

- **Cada tarefa é um nó do DAG** com ID estável (`T<onda>.<n>`), dependências, perfil de agente, entregáveis, critérios de aceite e prompt.
- **Regra das ondas:** uma tarefa só começa quando todas as suas dependências estão concluídas. As dependências de uma tarefa estão sempre em ondas anteriores, então **dentro de uma onda tudo roda em paralelo**. Algumas tarefas foram postas mais tarde do que o DAG permitiria, por prioridade; isso está indicado na própria tarefa.
- **Prompt efetivo de cada agente = [Preâmbulo comum (§7.2)](#72-preâmbulo-comum-vai-antes-de-todo-prompt-de-tarefa) + prompt da tarefa.** Cada agente roda em worktree e branch próprias. Orquestração, gates e merge estão na [§6](#6-paralelização-de-agentes).
- **Definição de pronto:**
  - todos os critérios de aceite marcados;
  - testes verdes;
  - `roadmap_sync --check` verde;
  - PR mergeado;
  - status atualizado na [§5.2](#52-tabela-de-tarefas-e-status);
  - entrada no registro de execução (§R5).
- **Tarefas 👤 são suas.** Só a H1 (gravações de baseline) bloqueia software, porque alimenta o golden set da T1.2.
- **Mudança de contrato** (tabelas, eventos, schemas, configs, prompts canônicos) exige três coisas: uma nova entrada em §R3, a edição do bloco canônico e um `roadmap_sync --write`.
- **A Parte III cita modelos, preços e versões de nov–dez/2026.** A T0.1 verifica tudo antes de qualquer código e registra o resultado em §R1. Se algo divergir, a verificação vence e o bloco canônico de `providers.yaml` (§3.6) é ajustado.

## 1. Objetivo, requisitos e princípios

**Objetivo pessoal:** sair do **B2 para o C1 em 6–12 meses**. Para isso, 15–20 h/semana de exposição total, sendo **60 min/dia de prática deliberada**, e progresso medido com números (WPM, pausas, muletas, interferência PB→EN, sub-scores CEFR), não pela sensação de fluência.

**Objetivo do produto:** um laboratório pessoal BYOK (*Bring Your Own Key*) que conversa com você por voz, registra o que você **realmente** falou, mede a pronúncia de forma objetiva, transforma seus erros em **cards falados** e **atividades**, e devolve esses alvos escondidos nas próximas conversas.

### Requisitos

| ID | Requisito |
| :-- | :-- |
| R1 | Conversa por voz com tutor que cria **fricção** (anti-bajulação), corrige com **prompts de autorreparo** (não *recasts*) e aponta **no máximo 1 erro crítico por turno**. |
| R2 | **Transcrição literal (verbatim)** da sua fala: erros, *um/uh*, repetições e falsos inícios preservados. |
| R3 | **Auditoria acústica objetiva (CAPT)** separada do LLM. O LLM nunca julga pronúncia sem evidência medida. |
| R4 | **Extração de insights pós-sessão** → grafo de erros PB→EN → **cards falados + atividades**. |
| R5 | **Cards falados FSRS-6:** pista situacional → você fala sem ver o texto → nota objetiva → retreino em *takes*. |
| R6 | **Reinjeção:** cards vencidos voltam escondidos na próxima conversa, e o uso espontâneo correto conta como revisão. |
| R7 | **Plano diário** equilibrado nos Quatro Pilares de Nation (25/25/25/25). |
| R8 | **Evolução mensurável** + ponte com humanos (dossiê para professor, Toastmasters, Episoden). Conversas humanas também viram insights. |
| R9 | **Banco de palavras + minigame de escuta.** Você cadastra palavras (ou aceita as sugeridas pelas conversas). O jogo toca o áudio e você escolhe a palavra entre 4 opções parecidas; depois, a tradução entre outras 4. O tempo é medido, o FSRS mostra menos o que você já domina e um ranking mostra o que você aprendeu. Falar a palavra é upgrade opcional (§4.5). |

### Princípios inegociáveis (vêm da evidência da Parte III)

| # | Princípio | Por quê |
| :-- | :-- | :-- |
| P1 | **Quatro Pilares:** 25% input, 25% produção, ≤25% estudo deliberado, ≥25% fluência | Sem o pilar de fluência, o conhecimento fica lento demais para o tempo real. |
| P2 | **Prompts > recasts** | Só 31% dos *recasts* geram *uptake*; prompts forçam o autorreparo (Lyster & Saito). |
| P3 | **O LLM verbaliza, não diagnostica acústica** | 39,6% dos diagnósticos de pronúncia por LLM são coerentes, mas errados. Falantes brasileiros têm a menor preservação de variação real (0,152). |
| P4 | **O ASR do diálogo não serve de evidência** | A normalização por intenção apaga erros ("she coming" → "she is coming"). |
| P5 | **Cards = frases inteiras com áudio nativo, treinadas faladas** | A conversa exige recuperação motora, não reconhecimento. |
| P6 | **Shadowing:** 5–8 repetições por trecho, sessões de 10–15 min | Evita fadiga e fossilização (Hamada/Shiki). |
| P7 | **4/3/2 modificado:** tópicos intercalados + *chunks* + 2–3 correções entre as entregas | Corrige tédio e baixa precisão do 4/3/2 clássico (Tran & Saito, 2021). |
| P8 | **Fricção humana semanal** | A prática só com IA estabiliza em 8–12 semanas. |
| P9 | **Pragmática explícita** | Maior efeito medido: g = 1,66. |

---

## 2. Decisões de arquitetura

### 2.1 App a ser clonado (Base-Mãe)

**Decisão original: fork do [`artcc/freelingo`](https://github.com/ArtCC/freelingo)** (Next.js 16 + FastAPI + PostgreSQL 16 + Redis 7 + Docker Compose, AGPL-3.0). Desde 06/12/2026 o repositório é um derivado **independente** (Capi Languages, ADR-067), sem `upstream` configurado.

**Por que ele:**
- O backend é Python, a mesma linguagem de Pipecat, LiveKit Agents, py-fsrs, Azure Speech SDK e SpeaKoach/OpenPronounce. Não há runtime duplicado.
- Já traz currículo CEFR A1–C2, nivelamento determinístico, voz via `/ws/conversation`, 50 role-plays, memória controlada pelo usuário, JWT com refresh em Redis, jogos de correção e SM-2 (que será trocado por FSRS-6).
- A AGPL-3.0 é livre para uso pessoal e *self-host*.

**Como o repositório fica:** `english-project/` vira um repositório git **privado** com `upstream = artcc/freelingo`. A estrutura de pastas, os componentes e os contratos estão na [§3 Arquitetura de código](#3-arquitetura-de-código), e a T0.2 confirma a estrutura real do FreeLingo em §R2.

**Rota alternativa (só se houver intenção comercial em código fechado):** fork do `pretzelai/openlingo` (MIT: Next.js 16 + Bun + Drizzle + Vercel AI SDK 6), com `@openrouter/ai-sdk-provider`, `ts-fsrs` v6 (FSRS-7, otimizador Rust/WASM) e **um** microserviço Python (Pipecat + LiveKit + CAPT). Todas as ondas continuam válidas trocando só a camada web (ADR-002).

**Referências de UX (sem clonar):**
- **Langua:** cards que reaparecem na conversa, implementado aqui como reinjeção.
- **ELSA/BoldVoice:** feedback fonêmico.
- **EchoWise:** *Confidence Trend*.

### 2.2 Doadores e política de licença

| Projeto | Licença | O que levar | Como |
| :-- | :-- | :-- | :-- |
| `wzsyyh/SpeaKoach` | MIT | CAPT local (faster-whisper + wav2vec2 IPA + CTC + GOP), **Estúdio de Takes**, 3 registros *casual/native/formal* | Código, com atribuição |
| `pretzelai/openlingo` | MIT | Ferramentas agênticas `readMemory/addMemory/rewriteAllMemory/createUnit/readArticle` e aulas a partir de artigos | Código, com atribuição |
| `hujiulin/EchoWise` | MIT | *Confidence Trend* (média móvel de 5 frases) e feedback discreto pós-turno | Código/UX, com atribuição |
| `mauroturner/local-ai-english-tutor` | **Sem licença** | Transcrição literal, 1 erro crítico/turno + relatório, contador de muletas, *drills* que não contam no placar, exportação para Anki | **Só a ideia. Não copiar código.** |
| `affromero/Sotto` | **PolyForm Noncommercial** | *Mastery gates*, episódio diário em áudio a partir das suas notas | **Só o conceito. Não copiar código.** |
| asbplayer + Anki (FSRS) + AnkiConnect | AGPL / — | Mineração de frases de vídeo, revisão móvel | Integração via API |
| `Halleck45/OpenPronounce` | AGPL-3.0 (≤0.4 MIT) | CAPT em CPU como reserva | Serviço separado, opcional |

Todo código transplantado é registrado em `THIRD_PARTY_NOTICES.txt`.

### 2.3 Stack de runtime

Os IDs exatos ficam no bloco canônico de `config/providers.yaml` (§3.6) e são validados pela T0.1 (§R1).

| Camada | Padrão | Alternativas | Observação |
| :-- | :-- | :-- | :-- |
| Web/UI | Next.js 16 (FreeLingo) + Estúdio de Takes | — | O microfone exige contexto seguro: `localhost` em dev, HTTPS no celular. |
| API, workers e dados | FastAPI + Redis 7 (filas) + PostgreSQL 16 + **pgvector** | — | Migrações Alembic. |
| Transporte de voz | **LiveKit Cloud** (borda em SP) + *Agent Worker* em **us-east** + **Pipecat** (LiveKitTransport, ParallelPipeline, Flows, Smart Turn v3.2) | — | Um worker em SP custaria cerca de +235 ms/turno. |
| **Modo A** (cascata) | Deepgram Flux → OpenRouter (`voice_fast`: gemini-3.1-flash-lite Priority / claude-haiku-5.5; `voice_nuance`: claude-sonnet-4.6) → Cartesia Sonic 3.6 | AssemblyAI Universal 3.6 Pro, ElevenLabs Scribe v3 Live; ElevenLabs v4 Turbo | ~750–1.000 ms estimados. Se o catálogo tiver claude-sonnet-5.5, a T0.1 compara. |
| **Modo B** (full-duplex) | OpenAI direta **gpt-realtime-2.1** (WebRTC, `semantic_vad`) | — | ~440 ms. Não passa pelo OpenRouter. |
| Verbatim (Trilha 2) | **AssemblyAI-STT-3.7** (`disfluencies: true`, `format_text: false`) | Speechmatics Melia 1 | Nunca usar o STT do diálogo como evidência. |
| CAPT (Trilha 2) | **Azure Speech Pronunciation Assessment** (SDK, `brazilsouth`, IPA, prosódia en-US) | **Speechace v9** (flag; `cefr_score`), SpeaKoach/OpenPronounce local | A prosódia só existe via SDK. |
| Insights e diagnóstico (Trilha 3) | OpenRouter `diagnostic_frontier`: claude-fable-5.2 / gpt-6.2-astra (`json_schema` + `require_parameters`) | claude-opus-5.5 | Fora do caminho crítico da voz. |
| SRS | **py-fsrs (FSRS-6)** + fsrs-optimizer | Na rota MIT: ts-fsrs v6 (FSRS-7) | Logs *append-only* em UTC. |
| TTS de referência e HVPT | Cartesia (velocidade 0,6–1,5) / ElevenLabs (multivoz para HVPT) | — | — |
| Áudio | MinIO local (S3-compatível) | R2/S3 | Retenção configurável. |
| Dados lexicais (minigame) | CMUdict (IPA e vizinhos fonéticos) + lista de frequência (`wordfreq`) | LLM `diagnostic_frontier` como reserva, sempre validado | Licenças dos dados a confirmar em §R1. |

> ⛔ **Proibidos (desligamento pela OpenAI):** `tts-1`, `tts-1-hd` e `gpt-4o-mini-tts` em **06/01/2027**; `whisper-1`, `gpt-4o-transcribe`, `gpt-4o-mini-transcribe` e `gpt-4o-transcribe-diarize` em **26/02/2027**.
> O OpenRouter fica só com os **LLMs de texto e raciocínio**. STT, TTS e Realtime vão direto aos provedores especializados.

### 2.4 Topologia

```text
Navegador/celular (SP) ──WebRTC──► LiveKit edge SP ──► Agent Worker us-east (Pipecat)
                                                         ├─► Deepgram Flux ─► OpenRouter LLM ─► Cartesia TTS   (Modo A)
                                                         ├─► OpenAI gpt-realtime-2.1                           (Modo B)
                                                         └─► fork do áudio bruto ─► MinIO ─► fila ─► workers de auditoria
                                                                                                  ├─► AssemblyAI-STT-3.7 (verbatim)
                                                                                                  ├─► Azure PA (brazilsouth)
                                                                                                  └─► Speechace v9 (flag)
FreeLingo (Next.js + FastAPI + Postgres/pgvector + Redis): local em dev; VPS + Caddy/HTTPS para uso diário
```

### 2.5 Perfis de orçamento (feature flags)

| Perfil | O que liga | Custo estimado (dossiê BYOK Q8, 02/12/2026; US$ 1 = R$ 5,57) |
| :-- | :-- | :-- |
| `lite` | `voice_fast` (Claude Haiku 5.5) + verbatim OpenAI + TTS OpenAI; sem full-duplex, sem CAPT | Piso ~US$ 35/mês (texto + STT/TTS do ciclo, sem GPT-Live) |
| `elite` (padrão) | + `voice_nuance` (Claude Sonnet 5.5), GPT-Live full-duplex, TTS/HVPT/episódio OpenAI | Típico **US$ 78–110/mês** em 20 h ativas: GPT-Live US$ 0,05/min ativo ≈ US$ 60 + texto (40 h) US$ 14–50 + STT US$ 3–10 + embeddings US$ 0,13/1M |
| `ultra` | + tutor OpenAI direto (`voice_openai`, `gpt-6.2-sol`); o CAPT continua desligado (não existe em OpenAI/OpenRouter) | Teto ~US$ 300/mês (fatura real pela telemetria T2.3) |

**Regras:**
- **Sem CAPT:** os três perfis têm `capt_primary`/`capt_cefr`/`capt_local` em `false` (§3.6) — a pronúncia é reportada **não medida** (ADR-062), não há Azure/Speechace a pagar e o HVPT continua com as 4 vozes OpenAI.
- O teto mensal de gasto fica no bloco canônico de `config/flags.yaml` (§3.6), com alerta em 80% (T2.3).
- **Dívida datada:** `gpt-4o-mini-tts` (TTS) desliga em **06/01/2027** e o `whisper-1` (timings por palavra) em **26/02/2027**; depois das datas o TTS muda de endpoint e as métricas por palavra ficam não medidas, com as consequências operacionais na §R6.
- **Conta honesta (K1 §5):** para volume puro de conversa, Gemini AI Plus (R$ 24,99) ou ChatGPT Go (R$ 39,90) saem mais baratos. O BYOK se paga pelo **controle**: verbatim, ciclo FSRS, reinjeção e GPT-Live full-duplex. Por isso você usa essas assinaturas desde o Dia 1 (H2) enquanto o sistema é construído.

---

## 3. Arquitetura de código

Esta é a visão de código do sistema-alvo. Os nomes reais das pastas do FreeLingo (aqui `frontend/` e `backend/`) e suas convenções são confirmados pela T0.2 em §R2. Se divergirem, §R2 prevalece e esta seção é ajustada via §R3.

### 3.1 Princípios de código

1. **Fork com costuras mínimas.**
   - Código novo vive em áreas próprias: `backend/app/ext/`, `frontend/src/features/`, `packages/` e `services/`.
   - Arquivos do upstream só são tocados nos **pontos de costura** listados em §R2: registro de routers, navegação e troca do SM-2.
   - Isso mantém barato o merge mensal do upstream.
2. **Contratos primeiro.** Schema `ep`, eventos, configs, rubrica, taxonomia e prompts são blocos canônicos deste arquivo (§3.5–§3.7 e Apêndice A). Eles viram código nas Ondas 1–2, antes das features. Tarefas paralelas programam contra contratos, nunca contra a implementação umas das outras.
3. **Três trilhas desacopladas por eventos:**
   - **Trilha 1 (diálogo):** tempo real.
   - **Trilha 2 (auditoria):** assíncrona.
   - **Trilha 3 (memória e evolução):** assíncrona.

   As trilhas só se falam por eventos e pelo banco. **Nada da auditoria entra no caminho crítico da voz.**
4. **Provedores atrás de interfaces.** LLM (`llm_router`), STT, TTS e CAPT têm uma interface e adaptadores. Trocar de provedor é mudar config, não código.
5. **Evidência rastreável.** Todo insight aponta para um `utterance_id`, e todo achado fonético aponta para o campo acústico de onde veio.
6. **Segredos só no servidor.** O navegador nunca vê chaves de provedores. O Modo B também roda no servidor (ADR-009).

### 3.2 Estrutura do repositório

```text
english-project/                         repo privado · upstream = artcc/freelingo
├── ROADMAP.md                           ÚNICA fonte de verdade (este arquivo)
├── docker-compose.yml                   (upstream) frontend, backend, postgres, redis
├── docker-compose.override.yml          nosso: pgvector, minio, workers, caddy, capt-local
├── .env.example                         todas as variáveis da §3.9, sem valores
├── THIRD_PARTY_NOTICES.txt              atribuições MIT/Apache/BSD dos doadores (append-only)
├── frontend/                            (upstream) Next.js 16
│   └── src/features/                    NOSSO código de UI: uma pasta por feature
│       ├── _contracts/                  tipos TS gerados dos JSON Schemas (não editar)
│       ├── _shared/audio/               gravação, player, waveform, velocidade (dono: T6.1)
│       ├── session/                     conversa A/B, persona/cenário/motor, verbatim ao vivo   T2.1 T3.1 T3.3 T4.2
│       ├── session-report/              relatório pós-sessão; aceitar/editar/descartar cards    T4.4
│       ├── today/                       tela "Hoje": plano, fila, Quatro Pilares                 T4.4 T7.1
│       ├── review/                      revisão oral (pista → fala → nota)                       T4.3
│       ├── studio/                      Estúdio de Takes                                         T6.1
│       ├── drills/                      shadowing e pares mínimos (HVPT)                         T6.4
│       ├── fluency-432/                 4/3/2 guiado                                             T5.3
│       ├── progress/                    painel de evolução                                       T8.2
│       ├── human/                       dossiê, formulário e upload de conversa humana           T7.5
│       ├── words/                       banco de palavras, minigame, ranking                     T3.6 T4.6 T6.5
│       └── capi-avatar/                 avatar Capi: lipsync em tempo real + planos de gestos     PR #35
├── backend/                             (upstream) FastAPI
│   └── app/ext/                         NOSSO backend, registrado no app por 1 router
│       ├── api/                         routers públicos (/api/ext/*) e internos (/internal/*)
│       │   ├── plan.py                  plano do dia + aderência dos Quatro Pilares              T7.1
│       │   └── progress.py              painel de evolução + CSV dos snapshots                   T8.2
│       ├── db/                          modelos SQLAlchemy do schema `ep` + repositórios         T2.2
│       ├── events/                      Redis Streams: publish/consume, idempotência, DLQ       T1.1
│       │   └── bridge.py                ponte SSE multi-processo (ADR-027, issue #17)
│       ├── telemetry/                   uso, custo, latência, teto mensal                        T2.3
│       ├── audit/                       audit_tracker: janela verbatim+CAPT → session.audit_complete  T6.4b
│       ├── tutor/                       prefixo + cauda, personas, ferramentas agênticas        T3.1
│       ├── srs/                         FSRS-6, fila, otimizador, reagendamento na ativação      T3.2 T8.1
│       ├── tts/                         TTS de referência + cache (OpenAI /v1/audio/speech)     T3.4
│       ├── verbatim/                    gpt-transcribe + timing whisper-1 + métricas            T4.2
│       ├── capt/                        desligado por config; Azure/Speechace p/ forks          T5.1 T5.2
│       ├── providers/                   cofre BYOK: cifra, validação, chave efetiva             BYOK
│       ├── insights/                    sintetizador v1/v2 + validador de evidência              T3.5 T6.3
│       ├── grading/                     avaliador semântico + rubrica CAPT→FSRS                  T4.3 T6.2
│       ├── reinjection/                 seleção de alvos + detector de uso espontâneo            T4.5
│       ├── planner/                     plano diário (Quatro Pilares)                            T7.1
│       ├── cefr/                        snapshots, índice PB→EN, gates, auditoria mensal        T7.2 T8.2
│       ├── scheduler/                   publica daily.tick/weekly.tick/cefr.audit (issue #18)    #18
│       ├── integrations/                anki/ · episode/ · dossier/ · human/                     T7.3 T7.4 T7.5
│       ├── words/                       banco, enriquecimento, distratores, jogo, nota, ranking  T3.6 T4.6 T6.5
│       └── workers/                     entrypoint: `python -m app.ext.workers --groups ...`
├── packages/
│   ├── contracts/                       JSON Schemas, modelos Pydantic gerados, eventos, SQL      T1.1
│   └── llm_router/                      OpenRouter + OpenAI direta, perfis, structured, sticky    T2.1
├── services/
│   ├── voice-engine/                    Pipecat + LiveKit · Agent Worker em us-east              T3.3 T4.1 T4.2 T5.3
│   │   ├── pipelines/                   live.py (GPT-Live) · mode_b_realtime.py · cascade · fork.py
│   │   ├── flows/                       four_three_two.py (Pipecat Flows)
│   │   └── backend_client.py            API interna: contexto, turnos, upload de áudio, fim
│   └── capt-local/                      opcional: SpeaKoach wav2vec2+CTC+GOP / OpenPronounce      T6.4
├── content/                             dados pedagógicos
│   ├── taxonomy/keys.yaml               GERADO (§3.6)    · pb_en.yaml (T0.4)
│   ├── rubrics/review_rubric.yaml       GERADO (§3.6)
│   ├── protocols/ drills/ scenarios/ personas.yaml                                                T0.4
│   ├── prompts/*.txt                    GERADOS do Apêndice A
│   └── schemas/*.json                   escritos na T1.1 conforme §4.1 (+ content_*.json da T0.4)
├── config/                              providers.yaml · flags.yaml — GERADOS (§3.6)
├── eval/                                golden/manifest.yaml · prompt_evals/ · e2e/ · reports/*.json · eval_*.py
├── scripts/                             roadmap_sync.py · lint_content.py · validate_schemas.py · usage_report.py
├── infra/                               caddy/ · livekit/ (deploy do worker) · backup/
├── .github/workflows/                   ci.yml (por PR) · evals.yml (manual/noturno, com orçamento)
└── sandbox/                             (gitignored) speakoach
```

### 3.3 Componentes em runtime

| Componente | Processo | Onde roda | Fala com |
| :-- | :-- | :-- | :-- |
| `frontend` (Next.js) | container | VPS ou local | backend (REST + SSE), LiveKit (WebRTC) |
| `backend` (FastAPI) | container | VPS ou local | Postgres, Redis, MinIO, LiveKit Server API, provedores não-tempo-real |
| `workers` | container (mesma imagem do backend, outro comando) | VPS ou local | Redis Streams, Postgres, MinIO, OpenAI (verbatim/TTS/embeddings), OpenRouter (texto); CAPT desligado |
| `scheduler` | container (mesma imagem do backend, `python -m app.ext.scheduler run`) | VPS ou local | Redis Streams (publica `daily.tick`, `weekly.tick` e `cefr.audit`); não abre transação na base |
| `voice-engine` | LiveKit Agent Worker | **us-east** (LiveKit Cloud Agents ou VPS em Ashburn) | LiveKit (borda em SP), OpenAI GPT-Live (Realtime como fallback), backend `/internal` (HTTPS); adaptadores Deepgram/Cartesia só na cascata de fork |
| `capt-local` | container opcional | local | workers (HTTP) |
| Postgres 16 + pgvector, Redis 7, MinIO | containers | VPS ou local | backend, workers |
| Caddy | container | VPS | HTTPS e roteamento de `/ws/*`, `/api/*` e `/internal/*` |

- **Uso diário:** VPS com HTTPS (preferencialmente em SP, porque a UI fica mais rápida). O caminho da voz **não** passa pelo VPS: vai do navegador à borda do LiveKit em SP e daí ao worker em us-east.
- **Desenvolvimento:** tudo roda local (`http://localhost` já é contexto seguro para o microfone), com o voice-engine local apontando para o LiveKit Cloud. As metas de latência só valem com o worker em us-east.

### 3.4 Fluxos principais

**Turno de voz (Modo A, cascata) e fim de sessão:**

```text
1. Navegador → POST /api/ext/sessions {kind, engine, persona, scenario}
   ← {session_id, livekit_url, token}; o backend despacha o agente para a sala ep-<session_id>
2. voice-engine → GET /internal/sessions/{id}/context ← {prefix, tail, profile, flags}
3. A cada turno, no voice-engine (us-east):
   mic ─► VAD local ─► Smart Turn v3.2 / Deepgram Flux (fim de turno) ─► llm_router.stream(prefix + histórico + tail)
       ─► Cartesia (TTS em streaming) ─► LiveKit ─► alto-falante        [barge-in: o cliente descarta o buffer de TTS]
   └─ fork (ParallelPipeline): buffer do turno do aluno ─► POST /internal/utterances (WAV + meta), assíncrono
4. backend: grava o WAV no MinIO → INSERT ep.utterances → XADD ep:utterance.recorded
5. worker verbatim: AssemblyAI → UPDATE utterances (verbatim, palavras, métricas) → ep:utterance.verbatim_ready → SSE
6. worker capt: Azure (ReferenceText = verbatim) [+ Speechace] → UPDATE utterances → ep:utterance.capt_ready
   → SSE na UI + evidência compacta enviada à sala (LiveKit data, tópico "ep.tail"):
     o voice-engine atualiza [ACOUSTIC_EVIDENCE] na cauda em memória, sem latência extra no turno
7. fim: voice-engine → POST /internal/sessions/{id}/end → ep:session.ended
8. audit_tracker: consome ep:session.ended; lê os turnos `learner` de ep.utterances e espera o verbatim de
   todos (+ azure_capt_json quando o perfil paga capt_primary), relendo as linhas a cada
   EP_SESSION_AUDIT_POLL_S (2 s); ao completar ou ao fim de EP_SESSION_AUDIT_TIMEOUT_S (90 s contados de
   ended_at) grava ep.voice_sessions.audit_status (complete/partial/timeout) e publica
   ep:session.audit_complete {session_id, status} — único produtor do gatilho da v2
9. worker insights (v1 consome session.ended; v2 consome session.audit_complete):
   ep.session_insights + error_nodes + spoken_cards + activities → ep:insights.ready, ep:card.created → SSE
10. worker tts (consome card.created): áudios do card em 0,75x/1,0x/1,15x → spoken_cards.reference_audio_url
```

**Voz do tutor e avatar Capi (PR #38):** o áudio TTS do tutor é tocado pelo `AudioQueue` do cliente;
cada `AudioBufferSourceNode` liga-se também a um `MediaStreamAudioDestinationNode` e o `CapiAvatar`
analisa esse stream a 30 fps (Web Audio → features DSP → 12 visemes) para mover a boca em tempo real,
enquanto planos de gestos com semente variam pose/expressão/olhar. O avatar fica estático sem sessão,
desliga o relógio com `prefers-reduced-motion` e não faz vídeo por utterance nem chamada de rede
(motor `capi-animation-engine`, §3.9).

**Modo B (full-duplex, motor preferido GPT-Live):** o passo 3 abre uma sessão *server-side* do
voice-engine ao `wss://api.openai.com/v1/live/sessions` (`gpt-live-1.1`, ADR-059). O protocolo
**não** é compatível com `/v1/realtime`: é um adaptador novo (`voice-engine/pipelines/live.py`) com
`session.start` (modelo, instruções A.1b + cauda A.2, voz e PCM16 16 kHz), append do áudio do aluno
por frame da sala e deltas de áudio/transcrição de saída. A chave continua **só no worker**
(ADR-009): nunca chega ao browser, a um payload do backend, a uma linha de log ou à sala — o
browser fala com o LiveKit, não com a OpenAI. O fork e os passos 4–10 são idênticos, a evidência
continua a ser o verbatim da T4.2 (as transcrições do motor são só de exibição) e os turnos são
delimitados localmente pelo VAD; como o protocolo não documenta um frame de cancel, o barge-in
limpa o buffer do transporte e deixa o servidor parar a resposta.

**Fallback e seleção de motor:** se o handshake do GPT-Live falhar (endpoint indisponível, socket
fechado antes de `session.started`, timeout), a sessão passa ao **modo B Realtime**
(`gpt-realtime-2.1` em `/v1/realtime`, `semantic_vad`/`eagerness: auto`) sem duplicar
`session.ended`; `realtime.alt: [{model: gpt-realtime-2.1, api: realtime}]` no `providers.yaml`
(§3.6) é a fonte do fallback e o VAD `semantic_vad` fica como default documentado. O motor é
selecionável entre `live` e `realtime` por `EP_VOICE_ENGINE=auto|live|realtime|cascade` (`auto`
segue `realtime.api`); com `api: live` uma sessão que pede `engine="cascade"` é **redirecionada**
para o motor full-duplex com o motivo registado, e a cascata antiga (Modo A, adaptadores
Deepgram/Cartesia) fica para forks e para `EP_VOICE_ENGINE=cascade` — não é o caminho do runtime
OpenAI+OpenRouter. **Não medido ainda:** nomes exatos dos campos do `session.start`/eventos,
latência de São Paulo e p50/p95 dependem de uma chave real (§R5, §R4.1).

**Revisão oral e Estúdio de Takes:**

```text
GET /api/ext/reviews/due → mostra só a pista em PT → grava a resposta → POST /api/ext/reviews/{card_id} (áudio)
  → verbatim + avaliação semântica (A.4) + CAPT roteirizado (ReferenceText = frase alvo) + latência até o início da fala
  → review_grader aplica a rubrica (§3.6) → rating 1–4 → FSRS reagenda → ep:review.logged
  → Again/Hard: abre o Estúdio → POST /api/ext/takes (síncrono, < 2 s p50) até nota ≥ 80 ou 8 repetições
```

**Modo 4/3/2 modificado (T5.3):**

```text
POST /api/ext/sessions {kind: "four_three_two", engine} → worker em ep-<session_id> com a cauda do tipo
→ voice_engine/flows/four_three_two.py (máquina de estados pura; Pipecat Flows é adaptador opcional):
  tema do domínio profissional + 3 recortes A/B/C → 3–5 chunks ditos uma vez → rodada 1 (4 min) →
  o fork T4.2 grava 1 WAV por entrega → verbatim T4.2 → 2–3 correções de autorreparo citando o verbatim
  (llm_router, nunca recast) → rodada 2 (3 min) → rodada 3 (2 min, gravada, sem feedback) → rubrica de
  4 critérios; 3/2/1 no dia curto. O tutor fica mudo durante a fala, exceto os sinais de 60/30/10 s.
  Métricas por rodada (wpm, MLR, fillers/100, pausas > 1 s) com as definições da T4.2, correções e
  sumário vão para o data topic LiveKit "ep.432" (não é rota REST).
  Fim: POST /internal/sessions/{id}/end → session.ended {kind: "four_three_two"} → insights v1 (T3.5).
  Motor: EP_FOUR_THREE_TWO_ENGINE=auto|cascade|realtime; sem OPENAI_API_KEY ou com profile sem realtime
  cai para a cascata com o motivo registado (regras da T4.1) — a sala criada como cascade continua cascade.
```

**Reinjeção:**

```text
POST /sessions → reinjection.select(user): 3–5 cards vencidos ou fracos → [HIDDEN_TARGETS] na cauda (prefixo intacto)
utterance.verbatim_ready → detector (structured) → alvo produzido corretamente? → review mode=spontaneous_live (4 fluente / 3 hesitante)
```

**Banco de palavras e minigame (§4.5):**

```text
POST /api/ext/words {term} → ep.words (status=enriching) → ep:word.created
worker word_enrichment: lexicon (CMUdict + frequência) + A.8 (structured)
  → traduções, IPA, homófonos, exemplo → ep:word.enriched
  ├─ worker words_audio: ≥ 4 vozes (serviço tts) → words.audio_json
  └─ worker word_distractors: candidatos (pares mínimos PB, vizinhos IPA/grafia, seu banco, falsos cognatos) + validação A.9
     → ep.word_distractors; com áudio e distratores prontos → status=ready → ep:word.ready
POST /api/ext/word-game/sessions {mode} → GET /next → seletor (erros → vencidas → novas → prática livre)
  → voz sorteada + 4 opções embaralhadas por etapa (gabarito só no servidor)
POST /answers (opção, tempo de reação, repetições) → feedback
  → fim da palavra: rubrica → FSRS preset words → ep.word_review_logs → GET /next
```

**Diário e semanal:**

```text
daily.tick (05:00 America/Sao_Paulo) → planner (plano dos Quatro Pilares) + episode (áudio de ~5 min:
  roteiro grounded nos 10 cards vencidos + "notas do dia" + 1 chunk pragmático; 2 vozes e pausas de
  repetição; MP3 em episodes/{user}/{day}/episode.mp3 e proveniência em ep.voice_sessions kind='episode')
  + audio_retention (varredura diária da retenção de áudio bruto; T9.2, §R6)
weekly.tick (seg 04:00)              → cefr_snapshot (5 bandas CEFR + índice PB→EN + métricas + CSV) +
  fsrs_optimizer (só a partir de 512 revisões inter-dias; depois a cada +20 % de revisões novas)
cefr.audit (1º dia, 04:00)           → auditoria CEFR mensal: painel de N examinadores + juiz separado
  (A.6), citação verbatim obrigatória por banda, veredito fundido em cefr_snapshots.fusion_audit_md
Ticks: o serviço `scheduler` (processo próprio, `python -m app.ext.scheduler run`) publica os três em
  America/Sao_Paulo; `--once` serve cron/systemd e publica só o que está vencido. Cada período tem
  marcador idempotente (`ep:scheduler:<event>:<chave>`, TTL 2/9/40 dias), por isso reinícios e execuções
  concorrentes não duplicam. `weekly.tick` e `cefr.audit` reportam o período **fechado** (segunda-feira e
  mês anteriores): é a semana que `cefr_snapshot` janela e o único mês que `cefr_audit` aceita
  (`month_in_progress` recusa o mês corrente). O planner não consome o tick: o plano nasce no primeiro
  `GET /plan/today` do dia (imutável depois, ADR-039). Os jobs também aceitam disparo manual pelas
  CLI/callables (`python -m app.ext.cefr snapshot|export`, `python -m app.ext.cefr.audit run|show`,
  `python -m app.ext.srs.optimizer run|status|rollback|reschedule`) e
  `EP_SCHEDULER_ENABLED`/`EP_SCHEDULER_POLL_S` controlam o serviço (ver §R6).
```

**Conversa humana no ciclo (T7.5):**

```text
POST /api/ext/human-sessions (multipart; consent=true)
  ├─ form/transcrição: backend grava voice_sessions(kind='human_upload') + um turno `learner` e publica
  │    session.audit_complete(complete) — o worker insights_v2 sintetiza cards e atividades
  └─ áudio WAV PCM16 16 kHz: backend guarda o ficheiro + turno-sentinela e publica session.ended
       → worker human_ingest diariza (AssemblyAI speaker_labels), escolhe a voz do aluno, fatia os
         segmentos do aluno em WAVs próprios, grava verbatim+palavras+métricas e publica utterance.recorded
       → verbatim re-anuncia (sem pagar STT outra vez) → CAPT → audit_tracker → session.audit_complete
       → insights_v2 → ep.insights.ready
  → spoken_cards(source='human_session') e, por período, POST /dossier (cache dossiers/{user}/{period_key}.json)
```

### 3.5 Contrato de dados: schema `ep` (canônico)

O schema `ep` fica isolado das tabelas do upstream, no mesmo Postgres 16. Ele é criado pelas migrações `ep_*` da T2.2. Um teste compara `pg_dump --schema-only -n ep` com este bloco (ADR-007).

O tipo de `user_id` foi confirmado na §R2: a PK de `users` do FreeLingo é `integer` (autoincrement), portanto `ep.user_id` é `integer` em todas as tabelas e as FKs para `users.id` são criadas na migração (ADR-014). As FKs para o upstream são criadas na migração.

<!-- canonical: packages/contracts/sql/ep_schema.sql -->
```sql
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
```

São **17 tabelas**:
- as 5 do K2 §3.1: `utterances`, `error_nodes`, `spoken_cards`, `spoken_review_logs`, `cefr_snapshots`;
- 6 de apoio ao ciclo: `voice_sessions`, `session_insights`, `activities`, `daily_plans`, `fsrs_parameters`, `provider_usage`;
- 5 do banco de palavras e do minigame: `words`, `word_distractors`, `word_game_sessions`, `word_game_answers`, `word_review_logs`;
- 1 dos segredos BYOK: `provider_credentials` (chave cifrada com AES-256-GCM; a chave-mestra fica fora do banco).

Palavras e cards nunca são apagados de fato: o status `archived` preserva os logs, que são *append-only*.

### 3.6 Configuração canônica

Os perfis abaixo são a fonte de `config/*.yaml` e `content/*`. Os IDs e preços vêm do K2 e serão confirmados em §R1.

<!-- canonical: config/providers.yaml -->
```yaml
# GERADO DE ROADMAP.md §3.6 — não edite; edite o ROADMAP e rode scripts/roadmap_sync.py --write
fx_brl_per_usd: 5.57          # rationale: PTAX venda 5,5686 em 01/12/2026 e 5,5430 em 27/11/2026 (BCB) — 5,57 segue válido; não mudar.
profiles:
  voice_fast:
    provider: openrouter
    model: anthropic/claude-haiku-5.5            # rationale: TROCA de google/gemini-3.1-flash-lite → claude-haiku-5.5 (dossier Q4): é o modelo mais rápido do catálogo e o mais barato que ainda segue o prompt anti-bajulação; US$ 0,10/0,50.
    alt: [anthropic/claude-sonnet-5.5]           # rationale: promoção do antigo primário a alternativa de qualidade; US$ 2,00/10,00 (o gemini-3.1-pro, US$ 2/12, sai do conjunto — a decisão §0.1 fixa Claude como família de texto do OpenRouter).
    params: {provider: {preferred_max_latency: {p90: 1.2}}, session_sticky: true}
    # rationale: inalterado na forma; `p90` é em SEGUNDOS e é só preferência (não bloqueia) e
    #            `session_sticky` é realizado pelo campo de request `session_id` do OpenRouter (máx. 256 chars).
    cost_usd_per_1m: {in: 0.10, out: 0.50, cache_read: 0.01}
    # rationale: preços oficiais do claude-haiku-5.5 (dossier Q4); `cache_read` é estimado a 10% do input
    #            porque a OpenRouter não publica o desconto por modelo — medir em §R4 e corrigir aqui.
  voice_nuance:
    provider: openrouter
    model: anthropic/claude-sonnet-5.5           # rationale: mantém o primário de nuance (US$ 2,00/10,00/0,10); sem mudança.
    alt: [anthropic/claude-fable-5.2]            # rationale: TROCA do claude-sonnet-4.6 → fable-5.2 como alternativa "nuance máxima": o 4.6 (3,00/15,00/0,30) é mais caro que o 5.5 e o fable-5.2 (8,00/40,00) já é o primário do diagnóstico.
    params: {provider: {preferred_max_latency: {p90: 1.2}}, session_sticky: true}
    cost_usd_per_1m: {in: 2.00, out: 10.00, cache_read: 0.10}   # rationale: preço oficial do claude-sonnet-5.5 (dossier Q4).
    flag: elite
  voice_openai:
    provider: openai
    model: gpt-6.2-sol                           # rationale: id confirmado na OpenAI; standard US$ 2,00/10,00; Fast mode 4,00/20,00 ("Priority" renomeado para "Fast" em 30/07/2026).
    cost_usd_per_1m: {in: 2.00, out: 10.00, cache_read: 0.10}   # rationale: cache-read real = 0,10 (era 0,20); conferido.
  diagnostic_frontier:
    provider: openrouter
    model: anthropic/claude-fable-5.2            # rationale: mantém o primário de diagnóstico (US$ 8,00/40,00); conferido.
    alt: [openai/gpt-6.2-astra, anthropic/claude-opus-5.5]   # rationale: ambos existem (8,00/40,00/0,40 e 4,00/20,00/0,20); o gpt-6.2-astra é o passe cruzado para sair do cluster Anthropic.
    params: {response_format: json_schema, provider: {require_parameters: true}}
    # rationale: `json_schema`/`structured_outputs` e `require_parameters` conferidos no OpenAPI e nos
    #            supported_parameters dos três modelos; só provedores que cumprem o schema respondem.
    cost_usd_per_1m: {in: 8.00, out: 40.00, cache_read: 0.20}   # rationale: cache-read real = 0,20 (era 0,40).
  stt_stream:
    provider: openai
    model: gpt-live-transcribe                   # rationale: TROCA de deepgram/flux-general-en → gpt-live-transcribe: o streaming passa a ser da OpenAI (decisão §0.1 remove a Deepgram do runtime); o worker legacy só lê este perfil e o Modo B usa o próprio Realtime.
    cost_usd_per_min: 0.0045                     # rationale: o gpt-live-transcribe não tem preço publicado separado; usa-se o preço oficial da transcrição OpenAI (US$ 0,0045/min, dossier S5) como estimativa conservadora — medir em §R4.
  stt_verbatim:
    provider: openai
    model: gpt-transcribe                        # rationale: TROCA de assemblyai-stt-3-7 → gpt-transcribe (US$ 0,0045/min): único STT de ficheiro da OpenAI e a decisão §0.1 remove a AssemblyAI. Devolve texto, NÃO devolve timestamps por palavra (dossier Q2/S7).
    params:
      prompt_preset: verbatim_fidelity           # rationale: nome do preset do cookbook "verbatim fidelity" (dossier Q2/S7); o texto canónico vive em `prompt` para o código nunca o hardcodar.
      prompt: >-
        Transcribe verbatim. Keep every filler, false start, repetition and
        self-correction exactly as spoken. Do not paraphrase, normalise or remove
        disfluencies. Use the punctuation the speaker's intonation implies.
      timing_model: whisper-1                    # rationale: ÚNICO caminho OpenAI para timestamps por palavra/segmento (verbose_json + timestamp_granularities[], dossier Q2/S7); desligado em 26/02/2027.
      timing_until: "2027-02-26"                 # rationale: data de shutdown do whisper-1 (dossier S9). Depois dela o worker devolve `words=None` e MLR/pausas internas ficam NÃO MEDIDAS (nunca inventar).
      response_format: json                      # rationale: o gpt-transcribe só devolve `text`; o verbose_json é exclusivo da segunda passagem whisper-1.
    cost_usd_per_min: 0.0045                     # rationale: preço oficial do gpt-transcribe (dossier S5); a segunda passagem whisper-1 usa o mesmo preço por minuto (não publicado separadamente) — estimativa a medir em §R4.
  realtime:
    provider: openai
    model: gpt-live-1.1                          # rationale: TROCA de gpt-realtime-2.1 → gpt-live-1.1: é a via full-duplex recomendada pela OpenAI (v1/live/sessions, turn-taking 0,798 s vs 1,41 s, dossier Q1/A1); não existe via OpenRouter.
    api: live                                    # rationale: chave nova do §3.6 consumida pelo voice-engine; `api: realtime` no fallback mantém o pipeline T4.1 intacto até à consolidação.
    alt: [{model: gpt-realtime-2.1, api: realtime}]   # rationale: fallback de runtime se o handshake /live/sessions falhar; formato de MAPA porque a API muda sem mudar de provedor (o worker lê `api`).
    params:
      turn_detection: {type: semantic_vad, eagerness: auto}
      # rationale: forma canónica session.audio.input.turn_detection (não session.turn_detection); eagerness aceita low/high, default auto. É também o VAD §R1 do fallback Realtime — os testes da T4.1 constroem o perfil a partir daqui.
      voices: {tutor: halo, alt: vesper}         # rationale: vozes do GPT-Live (dossier Q1); o pipeline live omite a voz quando o perfil não a declara.
    cost_usd_per_min_audio: {in: 0.05, out: 0.02}   # rationale: preço oficial do GPT-Live por minuto ativo (US$ 0,05 in / 0,02 out, dossier S5/S28); NÃO é por token como o Realtime (32/64 por 1M de tokens de áudio).
    flag: elite
  embeddings:
    provider: openai
    model: text-embedding-3-large                # rationale: TROCA de text-embedding-3-small → 3-large com dimensions=1536: melhor recall no MESMO índice pgvector(1536) (dossier Q6/S29); o default 3072 não cabe no índice atual.
    params: {dimensions: 1536}                   # rationale: une o preço do 3-large ao contrato do vector(1536) da ADR-010; um único modelo por índice.
    cost_usd_per_1m: {in: 0.13}                  # rationale: preço oficial US$ 0,13/1M tokens (dossier Q6/S29); embeddings não têm tokens de saída, por isso `out` fica omitido.
  tts_reference:
    provider: openai
    model: gpt-4o-mini-tts                       # rationale: TROCA de cartesia/sonic-3.6 → gpt-4o-mini-tts em /audio/speech (dossier Q3/S10): 13 vozes, `instructions` até 4096 chars, `speed` 0,25–4,0. DEPRECIADO — shutdown em 2027-01-06; o caminho substituto é o `alt` via Realtime.
    api: speech                                  # rationale: chave nova do §3.6 que distingue `/audio/speech` (esta release) da sessão Realtime (não implementada nesta release).
    params:
      voice: ballad                              # rationale: `params.voice` fixa a voz de referência do card; o default do projeto é en-GB (AGENTS.md), por isso a voz marcada `uk` no `tts_hvpt`.
      accent: uk
      voices:
        - {id: ballad, accent: uk, label: "Ballad (UK)"}
        - {id: onyx, accent: us, label: "Onyx (US)"}
      # rationale: DUAS vozes porque o episódio diário (T7.4) lê um diálogo de dois
      #            falantes (`synthesize_lines(voices_required=2)`); o card continua a
      #            usar a voz `uk` (params.voice + params.accent).
      speeds: [0.75, 1.0, 1.15]                  # rationale: inalterado (T3.4: mesma voz em 0,75x/1,0x/1,15x; o estúdio de takes lê daqui).
    alt: [{model: gpt-realtime-2.1-mini, api: realtime}]
    # rationale: o substituto nomeado do gpt-4o-mini-tts (dossier Q3/S11) só existe via sessão Realtime
    #            (PCM16 24 kHz, vozes marin/cedar); o /audio/speech não o aceita. O worker devolve
    #            `TTSEngineUnavailable` com a nota de migração em vez de tentar o endpoint errado.
    cost_usd_per_min: 0.015                      # rationale: preço oficial do gpt-4o-mini-tts (~US$ 0,015/min de áudio, dossier Q3/S10).
    cost_usd_per_1m_chars: [15, 25]              # rationale: a OpenAI só publica o preço por MINUTO; o ledger do T3.4 é por caractere. 1 min ≈ 1.000 caracteres a ~150 wpm ⇒ US$ 15/1M; a faixa [15, 25] cobre fala mais lenta — estimativa a substituir quando houver medição (§R4).
  tts_hvpt:
    provider: openai
    model: gpt-4o-mini-tts                       # rationale: mesma voz OpenAI do tts_reference.
    api: speech
    params:
      min_voices: 4                              # rationale: critério do T6.4 (HVPT com ≥ 4 vozes).
      accents: [us, uk, au, in]
      # rationale: os 4 acentos NATIVOS US/UK/AU/IN não estão documentados pela OpenAI (dossier Q3); o
      #            acento é pedido por `instructions` (best-effort) e validado por QA humano no §R4.
      accent_instructions:
        us: Speak with a General American accent.
        uk: Speak with a standard British (Received Pronunciation) accent.
        au: Speak with an Australian accent.
        in: Speak with an Indian English accent.
      voices:
        - {id: alloy, accent: us, label: "Alloy (US)"}
        - {id: ballad, accent: uk, label: "Ballad (UK)"}
        - {id: coral, accent: au, label: "Coral (AU)"}
        - {id: sage, accent: in, label: "Sage (IN)"}
      # rationale: as 4 vozes vêm da lista documentada de 13 (dossier Q3/S10); o mapeamento US/UK/AU/IN
      #            é best-effort nosso (a OpenAI não declara acento nativo por voz), por isso o
      #            `instruction` é obrigatório e não há promessa de acento nativo.
  capt_primary:
    provider: none
    enabled: false
    # rationale: nenhum dos dois provedores (OpenAI/OpenRouter) tem avaliação de pronúncia acústica
    #            (dossier Q7/A3) e a decisão §0.5 desliga o CAPT por configuração: o worker não publica
    #            `utterance.capt_ready` e a pronúncia fica NÃO MEDIDA (nunca uma nota inventada).
    #            O código Azure fica no repositório para forks que voltem a ligar o perfil.
  capt_cefr:
    provider: none
    enabled: false
    # rationale: o Speechace era o passe `ultra` opcional; sai do runtime pela mesma razão do capt_primary (§0.5). Código mantido para forks.
  capt_local:
    provider: none
    enabled: false
    # rationale: o CAPT local (SpeaKoach/wav2vec2) exigia o serviço `capt-local`; fica fora do runtime por decisão §0.5 e o código é mantido para forks.
  lexicon:
    provider: local
    model: cmudict+wordfreq                      # rationale: licenças resolvidas — CMUdict BSD-2-Clause; wordfreq Apache-2.0 (código) e dados com NOTICE próprio. Atribuição tem de cobrir os dois.
    alt: [diagnostic_frontier]                   # rationale: inalterado.
forbidden_models: [tts-1, tts-1-hd, gpt-4o-transcribe, gpt-4o-mini-transcribe, gpt-4o-transcribe-diarize]
# rationale: a lista de modelos proibidos perde `gpt-4o-mini-tts` e `whisper-1` porque passam a ser o
#            caminho DOCUMENTADO desta release (TTS primário e timing por palavra), com data de shutdown
#            no calendário de deprecação (06/01/2027 e 26/02/2027). Os restantes continuam proibidos.
```

<!-- canonical: config/flags.yaml -->
```yaml
# GERADO DE ROADMAP.md §3.6 — não edite; edite o ROADMAP e rode scripts/roadmap_sync.py --write
active_profile: elite             # lite | elite | ultra (§2.5); ultra usa o tutor OpenAI direto (voice_openai)
monthly_cap_usd: 100              # teto mensal; alerta em 80%, bloqueio dos opcionais em 100%
alert_threshold: 0.8
providers: [openai, openrouter]   # rationale: runtime só com estes dois provedores de IA (decisão §0.1 do plano BYOK);
                                  #            nenhum Azure/AssemblyAI/Cartesia/ElevenLabs/Deepgram/Speechace em runtime.
byok_required: true               # rationale: as duas chaves são pedidas e validadas no site no primeiro arranque (plano §0.8);
                                  #            sem elas o app não liberta e o ambiente é só fallback de operação.
profiles:
  lite:  {voice_profile: voice_fast,   realtime: false, capt_primary: false, capt_cefr: false, capt_local: false}
  elite: {voice_profile: voice_nuance, realtime: true,  capt_primary: false, capt_cefr: false, capt_local: false}
  ultra: {voice_profile: voice_openai, realtime: true,  capt_primary: false, capt_cefr: false, capt_local: false}
  # rationale: `capt_*` fica explicitamente false nos três perfis porque os provedores de CAPT estão
  #            desligados em §3.6 (`provider: none`); o kill switch da T5.1 continua por perfil para forks.
srs:
  desired_retention: 0.90
  learning_steps: ["1m", "10m"]
  relearning_steps: ["10m"]
  enable_fuzzing: true
  new_cards_per_day: 10
  optimizer_min_reviews: 512
  optimizer_reoptimize_growth: 0.20
# rationale: T4.5 acrescentou `enabled` (kill switch; bloco ausente também desliga) e `detector_profile`
#            (uma chamada por turno no perfil barato: ~US$ 0,008 por sessão de 20 turnos com `voice_fast`
#            contra ~US$ 0,25 com `diagnostic_frontier`). Sem as chaves o código usa `true`/`voice_fast`.
reinjection: {targets_per_session: [3, 5], mastered_threshold: 0.85, include_words: false, words_per_session: 2, detector_profile: voice_fast, enabled: true}
insights:
  version: 1                        # v1 (texto) é o default; a v2 multimodal corre pelo evento
                                    # session.audit_complete e pelo worker insights_v2 (prompt A.3 +
                                    # addendum em código até à revisão do Apêndice A, T6.3)
  dedup_similarity: 0.88
  max_patterns: 3
  max_collocations: 3
  cards: [3, 6]
  activities: [2, 4]
  ewma_alpha: 0.3                   # T6.3: suavização do ewma_mastery (revisões + uso espontâneo)
  max_pronunciation_findings: 8     # T6.3: teto de achados fonéticos (o schema não tem maxItems)
search:
  vector_weight: 0.7
  fts_weight: 0.3
  rrf_k: 60
  candidates: 50
  hnsw_iterative_scan: relaxed_order   # pgvector >= 0.8
audit: {session_audit_timeout_s: 90}
daily_plan: {minutes: 60, strands: {input: 0.25, study: 0.25, fluency: 0.25, output: 0.25}, tolerance_pp: 5}
shadowing: {passage_seconds: [60, 90], max_reps: 8, min_reps: 5, session_minutes: [10, 15]}
word_game:
  options_per_step: 4
  new_words_per_day: 15
  requeue_after_error: [3, 5]        # a palavra errada volta depois de 3–5 outras
  min_gap: 3                         # nunca repete a mesma palavra a menos de 3 itens
  mastered_check_rate: 0.05          # amostra de dominadas na prática livre
  time_attack_s: [60, 120]
  hvpt_min_voices: 4
  slow_replay_speed: 0.75
  tiers_stability_days: {learning: 3, mastered: 21}   # < 3 aprendendo · 3–21 consolidando · ≥ 21 dominada
  distractors: {pool_size: 8, listen_max_ipa_edit: 2, prefer_user_bank: true, exclude_homophones: true, drop_after_ambiguous_reports: 2}
  pronunciation: {enabled: false, affects_rating: false, min_word_precision_to_affect: 0.80,
                  engine: capt_primary}   # passo 3 opcional (T6.5); nota indicativa (ADR-012/ADR-035)
# rationale: T7.3 — a ponte é opt-in; o código lê este bloco e as EP_ANKI_* (env) têm precedência.
#            `api_key` só existe no ambiente (segredo), nunca no YAML.
anki:
  enabled: false
  base_url: http://127.0.0.1:8765   # headless: http://127.0.0.1:8766/api
  note_type: "EP Spoken Card"
  deck: "English::Spoken"
  mining_deck: "English::Mining"
  vocab_deck: "English::Vocabulary"
  export_on_create: true
  import_reviews: true
  timeout_s: 10
  max_retries: 2
# rationale: T9.2 — janela de retenção dos áudios BRUTOS do aluno (`utterances/` e o áudio de `takes/`);
#            o código lê esta chave, `EP_AUDIO_RETENTION_DAYS` (env) tem precedência e o kill switch
#            `EP_AUDIO_RETENTION_ENABLED` vive só no ambiente. O "apagar meus áudios" não depende da
#            janela nem do kill switch. O áudio pago/gerado e os documentos derivados são preservados
#            (ADR-051, §R6).
audio_retention_days: 90
# rationale: T7.2 — snapshot semanal CEFR e mastery gates. `cefr.gates.enabled` fica false até
#            ativação explícita; desligado, os seams upstream são no-op. As bandas/limiares são
#            heurísticas pedagógicas com fallback documentado no código e o perfil é o mesmo
#            `diagnostic_frontier` do A.3/A.6. `interference_weights` é opcional: omitido, vale a
#            classe `detect` de `content/taxonomy/keys.yaml`.
cefr:
  snapshot:
    assessment_profile: diagnostic_frontier
    max_utterances: 12
    max_quote_chars: 240
    min_quote_chars: 4
    pron_score_weights: {accuracy_score: 0.4, pron_score: 0.3, prosody_score: 0.2, fluency_score: 0.1}
    pron_bands:  {C2: 92, C1: 85, B2: 75, B1: 65, A2: 50, A1: 35}
    wpm_bands:   {C2: 170, C1: 150, B2: 120, B1: 100, A2: 70, A1: 40}
    mlr_bands:   {C2: 15, C1: 12, B2: 9, B1: 7, A2: 5, A1: 3}
    filler_bands: {C2: 1.0, C1: 2.5, B2: 4.5, B1: 7.0, A2: 10.0, A1: 15.0}
    fluency_weights: {wpm: 0.5, mean_length_run: 0.3, filler_rate_per_100w: 0.2}
  interference_weights:
    pb_epenthesis: 1.0
    pb_palatalization: 1.0
    vowel_collapse: 1.0
    stress_timing: 0.9
    pro_drop_syntax: 0.8
    passive_overlap: 0.8
    collocation_gap: 0.8
    pragmatic_hedging: 0.6
  gates:
    enabled: false                     # kill switch; desligado os seams upstream são no-op
    unit:  {min_demonstrations: 3, threshold: 0.80}
    level: {min_demonstrations: 3, threshold: 0.75}
  audit:
    enabled: true
    require_provider: true             # sem chave LLM o job sai SKIP honesto (`no_provider_key`)
    panel_profiles: [diagnostic_frontier]
    judge_profile: diagnostic_frontier
    target_sessions: 3                 # A.6: as 3 gravações do mês
    max_utterances_per_session: 8
    max_quote_chars: 240
    min_quote_chars: 4
    min_sessions: 1
    min_spoken_words: 60
# rationale: T7.4 — kill switch e custo do episódio matinal; o código lê este bloco e as EP_EPISODE_*
#            têm precedência. O MP3 é a concatenação dos clipes do T3.4 + quadros MPEG silenciosos
#            (sem ffmpeg); `utc_offset_h` fixa o dia local do job de 05:00 (BRT, sem DST desde 2019).
episode:
  enabled: true
  due_cards: 10
  target_seconds: 300
  pause_ms: 3000
  script_profile: voice_fast
  tts_profile: tts_reference
  voices: 2
  daily_cost_limit_usd: 0.75
  notes_max_chars: 1200
  notes_lookback_days: 3
  max_attempts: 2
  utc_offset_h: -3
# rationale: T7.5 — o dossiê é determinístico por período e cacheado em dossiers/{user}/{period_key}.json;
#            uma cache corrompida é miss. O código lê este bloco e as EP_DOSSIER_* têm precedência;
#            `suggestions` é a faixa [min, max] de sugestões de treino.
dossier:
  top_errors: 5
  clips: 3
  quotes_per_pattern: 3
  pronunciation_findings: 5
  suggestions: [3, 5]
  trend_weeks: 8
  quote_max_chars: 400
# rationale: T8.2 — a comparação H1 × H6 do painel usa os uploads humanos da T7.5 etiquetados no
#            `source`/`context` do manifesto; sem tabela nova. As etiquetas de re-gravação são testadas
#            antes de `baseline` para "re-gravação do baseline" não virar H1.
progress:
  baseline:
    tokens: [baseline, h1]
    recheck_tokens: [recheck, h6, regrav, re-grav, retake]
```

<!-- canonical: content/rubrics/review_rubric.yaml -->
```yaml
# GERADO DE ROADMAP.md §3.6 — Rubrica CAPT → FSRS (K2 §3.2). Avaliação na ordem de "precedence"; sem match → default.
precedence: [again, hard, easy, good]
default: hard
again: {any_of: {target_structure_present: false, accuracy_lt: 65, prosody_lt: 60, speech_onset_gt_s: 6.0}}
hard:  {any_of: {accuracy_between: [65, 79], long_midclause_pause: true, fillers_gte: 2, speech_onset_between_s: [3.5, 6.0]}}
easy:  {any_of: [{all_of: {accuracy_gte: 90, prosody_gte: 85, fillers_eq: 0, anomalous_pauses: false, speech_onset_lt_s: 1.5}},
                 {spontaneous_live_correct: true}]}
good:  {all_of: {target_structure_present: true, accuracy_gte: 80, prosody_gte: 75, critical_pb_interference: false,
                 speech_onset_between_s: [1.5, 3.5]}}
fallback_without_capt:
  again: {any_of: {target_structure_present: false, meaning_ok: false, speech_onset_gt_s: 6.0}}
  hard:  {any_of: {fillers_gte: 2, speech_onset_between_s: [3.5, 6.0]}}
  easy:  {all_of: {target_structure_present: true, meaning_ok: true, fillers_eq: 0, speech_onset_lt_s: 1.5}}
  good:  {all_of: {target_structure_present: true, meaning_ok: true}}
on_again_or_hard: {open_studio: true, guide_speeds: [0.75, 1.0], target_score: 80, max_reps_per_passage: 8}
fsrs_on_good: {use_default_interval: true, release_for_reinjection: true}
fsrs_on_easy: {boost_stability: true, lower_error_node_priority: true}
```

<!-- canonical: content/rubrics/word_game_rubric.yaml -->
```yaml
# GERADO DE ROADMAP.md §3.6 — nota FSRS (preset words) por aparição no minigame (§4.5). Tempos em segundos.
precedence: [again, hard, easy, good]
default: good
again: {any_of: {listen_correct: false, translate_correct: false}}
hard:  {any_of: {replays_gte: 2, listen_rt_gt: 4.0, translate_rt_gt: 5.0}}
easy:  {all_of: {replays_eq: 0, listen_rt_lte: 1.5, translate_rt_lte: 2.0}}
good:  {all_of: {listen_correct: true, translate_correct: true}}
rt_clock: {listen: from_audio_end, translate: from_options_shown, min_ms: 0}
pronunciation_step: {affects_rating: false}    # só muda via §R3 após validação (T6.5, ADR-012)
```

<!-- canonical: content/taxonomy/keys.yaml -->
```yaml
# GERADO DE ROADMAP.md §3.6 — chaves da taxonomia PB→EN (§4.2) e mapa para atividades (§4.3)
taxonomy:
  pb_epenthesis:     {detect: acoustic,         activities: [shadowing, minimal_pairs]}
  pb_palatalization: {detect: acoustic,         activities: [shadowing, minimal_pairs]}
  vowel_collapse:    {detect: acoustic,         activities: [minimal_pairs]}
  stress_timing:     {detect: acoustic_prosody, activities: [shadowing]}
  pro_drop_syntax:   {detect: text,             activities: [self_repair_drill]}
  passive_overlap:   {detect: text,             activities: [self_repair_drill]}
  collocation_gap:   {detect: text,             activities: [chunk_drill, register_rewrite]}
  pragmatic_hedging: {detect: text_context,     activities: [pragmatics_roleplay, register_rewrite]}
activities:
  minimal_pairs:       {strand: study}
  shadowing:           {strand: study}
  self_repair_drill:   {strand: study}
  chunk_drill:         {strand: study}
  register_rewrite:    {strand: study}
  pragmatics_roleplay: {strand: output}
  four_three_two:      {strand: fluency}
  mining:              {strand: input}
  word_game:           {strand: study}
```

### 3.7 Eventos e API

<!-- canonical: packages/contracts/events.yaml -->
```yaml
# GERADO DE ROADMAP.md §3.7 — barramento de eventos (ADR-004)
transport: redis_streams          # reaproveitar o mecanismo do upstream se §R2 indicar um equivalente
prefix: "ep:"
retry: {max_attempts: 3, backoff_s: [2, 10, 60], dead_letter: "ep:dlq"}
events:
  utterance.recorded:       {producer: [backend /internal/utterances, human_ingest], consumers: [verbatim], key: utterance_id,
                             payload: [utterance_id, session_id, speaker, audio_s3_uri]}
  utterance.verbatim_ready: {producer: verbatim, consumers: [capt, reinjection, sse], key: utterance_id,
                             payload: [utterance_id, session_id]}
  utterance.capt_ready:     {producer: capt, consumers: [sse, tail_push], key: "utterance_id:engine",
                             payload: [utterance_id, session_id, engine]}
  session.ended:            {producer: backend, consumers: [insights_v1, audit_tracker, human_ingest], key: session_id,
                             payload: [session_id, kind]}
  session.audit_complete:   {producer: audit_tracker, consumers: [insights_v2], key: session_id,
                             payload: [session_id, status]}
  insights.ready:           {producer: insights, consumers: [sse, planner], key: "session_id:version",
                             payload: [session_id, version]}
  card.created:             {producer: [insights, mining, human], consumers: [tts, anki_export], key: card_id,
                             payload: [card_id]}
  review.logged:            {producer: srs, consumers: [cefr, reinjection], key: log_id, payload: [log_id, card_id, mode]}
  word.created:             {producer: backend /api/ext/words, consumers: [word_enrichment], key: word_id, payload: [word_id]}
  word.enriched:            {producer: word_enrichment, consumers: [words_audio, word_distractors], key: word_id,
                             payload: [word_id]}
  word.ready:               {producer: [words_audio, word_distractors], consumers: [sse], key: word_id, payload: [word_id]}
  daily.tick:               {producer: "scheduler 05:00 America/Sao_Paulo", consumers: [planner, episode, audio_retention], key: date,
                             payload: [date]}
  weekly.tick:              {producer: "scheduler seg 04:00", consumers: [cefr_snapshot, fsrs_optimizer], key: week_start,
                             payload: [week_start]}
  # T8.2 — consumido pelo grupo `cefr_audit`; o produtor é o serviço `scheduler` (1.º dia, 04:00
  #        America/Sao_Paulo). Como `weekly.tick`, reporta o período FECHADO (mês anterior): é o único
  #        que `cefr_audit` aceita (`month_in_progress` recusa o mês corrente; ver §3.4 e §R6).
  cefr.audit:               {producer: "scheduler 1st 04:00 America/Sao_Paulo", consumers: [cefr_audit], key: month,
                             payload: [month]}
```

**Semântica do `session.audit_complete` (T6.4b):** `status` ∈ `complete` | `partial` | `timeout`. O produtor
(`audit_tracker`, grupo de workers) consome só `session.ended`, lê as linhas commitadas de
`ep.utterances`/`ep.voice_sessions` e não reconsome os eventos de prontidão — um `utterance.verbatim_ready`
perdido custa latência, nunca correção. A transição de `audit_status` (`pending → terminal`) é atómica e o
evento sai só depois do commit; `partial`/`timeout` também disparam a v2, que sintetiza a evidência que
existir. A reentrega re-anuncia o status persistido e o barramento deduplica `(session_id, payload)`.
Os modos `form`/`transcript` da conversa humana (T7.5) são síncronos e publicam este evento diretamente do
backend, que fecha a auditoria em `complete`; o campo `producer` mantém `audit_tracker` porque é ele o
produtor das sessões de voz (exceção documentada para os modos síncronos).

**Grupos de workers** (seam append-only de `backend/app/ext/workers/__main__.py`, `--groups ...`):
`verbatim` (`utterance.recorded`), `capt` (`utterance.verbatim_ready`), `insights` (`session.ended`),
`insights_v2` (`session.audit_complete`), `audit_tracker` (`session.ended`), `human_ingest` (`session.ended`),
`word_enrichment` (`word.created`), `word_distractors`/`words_audio` (`word.enriched`), `anki_export`
(`card.created`), `cefr_snapshot` e `fsrs_optimizer` (`weekly.tick`), `cefr_audit` (`cefr.audit`) e `episode`
(`daily.tick`), e `audio_retention` (`daily.tick`, varredura diária da retenção de áudio, T9.2). Os três ticks
têm produtor no repositório: o serviço `scheduler` (§3.3) publica-os com marcador idempotente por período
(`ep:scheduler:<event>:<chave>`) e `weekly.tick`/`cefr.audit` reportam o período **fechado** (semana/mês
anterior). O `cefr_audit` continua a fazer `SKIP` honesto sem chave de provedor. O `planner` não é um grupo de
worker: o plano nasce no primeiro `GET /plan/today` (ADR-039).

**Tópicos de dados da sala (LiveKit, não são rotas):** `ep.432` (T5.3) — métricas por rodada, correções de
autorreparo, sinais, autoavaliação e sumário do 4/3/2 (payload snake_case, contrato em
`frontend/src/features/fluency-432/contract.ts`).

**Ponte SSE entre processos (ADR-027, issue #17):** com `EP_EVENT_TRANSPORT=redis_streams`, o backend instala
no lifespan (seam `app.ext.api.mount_ext`) um consumidor do grupo `sse_bridge` que lê só
`utterance.verbatim_ready`, `utterance.capt_ready` e `insights.ready` e os entrega ao fan-out local por
`EventBus.dispatch` — sem republicar (nenhum segundo write, retry ou efeito no ledger), com dedupe por
`(evento, id)` e uma task por evento. Com o transporte em memória não há ponte: o fan-out in-process já chega
ao SSE. Assume uma réplica de backend (um consumer group distribui as mensagens entre consumidores).

**API pública** (`/api/ext`, autenticada pelo JWT do FreeLingo):

| Rota | Função | Tarefa |
| :-- | :-- | :-- |
| `POST /sessions` | Cria a sessão de voz e devolve o token LiveKit | T3.3 |
| `POST /sessions/{id}/end` | Encerra a sessão | T3.3 |
| `GET /sessions/{id}/stream` | SSE com `verbatim_ready`, `capt_ready` e `insights_ready` | T4.2 |
| `GET /sessions/{id}/insights` | Relatório da sessão | T4.4 |
| `PATCH /cards/{id}` | Aceitar, editar ou descartar um card | T4.4 |
| `GET /reviews/due` | Fila de revisão oral: pista situacional, contadores e orçamento de novas | T4.3 |
| `POST /reviews/{card_id}` | Resposta falada (multipart) → nota; `override_rating` apenda a correção; a resposta ganha `rubric_table` e `open_studio` (aditivos, T6.2) | T4.3, T6.2 |
| `POST /takes` | Novo *take* → avaliação CAPT síncrona (< 2 s p50): marcas, IPA esperado × ouvido, dica PB e progressão | T6.1 |
| `GET /takes/{card_id}` | Abre o Estúdio: card, frase-alvo, 3 registos com áudio-guia 0,75x/1,0x/1,15x e histórico | T6.1 |
| `GET /takes/{card_id}/history` | Histórico de takes do card com a melhor nota (all-time) | T6.1 |
| `GET /drills` | Menu dos drills: protocolo de shadowing, famílias de pares mínimos e estado do CAPT local | T6.4 |
| `GET /drills/shadowing/excerpts` | Trechos embutidos de 60–90 s com legendas (sem pagar TTS) | T6.4 |
| `POST /drills/shadowing/audio` | Áudio-guia T3.4 nas 3 velocidades (trecho embutido ou importado) | T6.4 |
| `POST /drills/shadowing/evaluate` | Grava a última tentativa e devolve ProsodyScore/contorno da T5.1 | T6.4 |
| `GET /drills/minimal-pairs` | Página ABX priorizada pelos `error_nodes` mais fracos (≥4 vozes/sotaques) | T6.4 |
| `POST /drills/minimal-pairs/{pair_id}/production` | Produção do par → nota indicativa do CAPT (não altera FSRS/placar) | T6.4 |
| `GET /plan/today` | Plano do dia: itens por pilar com "porquê" e origem, aderência semanal, fila/atividades e sequência; imutável depois do primeiro pedido do dia | T7.1 |
| `GET /plan/adherence` | Aderência semanal dos Quatro Pilares: minutos reais vs. meta, ±`tolerance_pp` e ritmo vs. dias decorridos (`?week_start=` normaliza para a segunda) | T7.1 |
| `POST /activities/{id}/complete` | Conclui uma atividade do plano (`{minutes_spent?, result?}`); os minutos reais alimentam a aderência e a chamada é idempotente | T7.1 |
| `GET /progress` | Painel de evolução: séries semanais (WPM/MLR/fillers), índice PB→EN, 5 bandas CEFR, retenção FSRS real × alvo, tempo por pilar, custo R$/h, Confidence Trend, baseline H1 × H6, faixas do banco de palavras e auditoria mensal | T8.2 |
| `GET /progress/cefr.csv` | Série histórica dos snapshots semanais em CSV (cabeçalho canónico) | T7.2, T8.2 |
| `GET /usage` | Custos e uso por provedor | T2.3 |
| `POST /dossier` | Gera o dossiê do período para o tutor humano (idempotente por `period_key`; `refresh=true` regera) | T7.5 |
| `GET /dossier/{period_key}` | Lê o dossiê já gerado para o período | T7.5 |
| `GET /dossier/{period_key}/export?format=` | Exporta o dossiê em Markdown, texto ou JSON | T7.5 |
| `POST /human-sessions` | Formulário, transcrição ou gravação WAV de uma conversa humana (consentimento obrigatório) → mesmo pipeline do insights v2 | T7.5 |
| `GET /human-sessions/{id}` | Progresso da ingestão: `queued`/`processing`/`transcribing`/`analyzing`/`ready`/`failed` + contadores comprometidos | T7.5 |
| `GET /episode/today` | Episódio de áudio do dia: status, roteiro, URLs assinadas, custo e motivo de skip | T7.4 |
| `GET /episode/today/download` | MP3 do episódio (anexo) para ouvir no trânsito | T7.4 |
| `POST /episode/generate` | Gera (ou regenera, idempotente) o episódio de hoje sob o limite diário de custo | T7.4 |
| `GET /episode/notes` · `PUT /episode/notes` | Campo "notas do dia" (JSON aditivo no object store, sem coluna no schema `ep`) | T7.4 |
| `GET /anki/status` | Saúde da ponte: configuração, AnkiConnect e contadores do espelho | T7.3 |
| `POST /anki/export` | Espelha os cards ativos sem `anki_note_id` no note type `EP Spoken Card` | T7.3 |
| `POST /anki/export/{card_id}` | Espelha um card (idempotente) | T7.3 |
| `POST /anki/import/mining` | Importa frases/palavras do asbplayer (decks de mineração/vocabulário) | T7.3 |
| `POST /anki/import/reviews` | Traz revisões do Anki como logs `anki_mobile` (anti-dupla-contagem) | T7.3 |
| `POST /anki/sync` | Executa as três pernas (export, mineração, revisões) numa operação | T7.3 |
| `POST /words` | Cadastra uma palavra ou aceita uma sugestão → `word.created` | T3.6 |
| `GET /words` · `PATCH /words/{id}` | Banco de palavras: listar, editar, suspender, arquivar | T3.6 |
| `POST /word-game/sessions` | Inicia uma partida (`endless`, `time_attack_60`, `time_attack_120`) | T4.6 |
| `GET /word-game/next` | Próxima palavra: URL do áudio (voz sorteada) + opções embaralhadas das 2 etapas, sem gabarito | T4.6 |
| `POST /word-game/answers` | Resposta de uma etapa (opção, tempo de reação, repetições) → feedback; no fim da palavra, nota FSRS | T4.6 |
| `POST /word-game/ambiguous` | Reporta opção ambígua: o distrator sai da pool após 2 reportes | T4.6 |
| `POST /word-game/sessions/{id}/end` | Fecha a partida e atualiza os recordes | T4.6 |
| `GET /words/ranking` | Ranking por domínio, faixas e recordes | T4.6 |
| `POST /word-game/pronounce` | (Upgrade) fala da palavra → CAPT roteirizado | T6.5 |
| `GET /privacy/audio` | Política de retenção dos áudios brutos, famílias preservadas e objetos/bytes guardados do titular | T9.2 |
| `DELETE /privacy/audio` | "Apagar meus áudios": apaga as gravações brutas do titular, limpa `audio_s3_uri` e é idempotente; falha do store → `503`, nunca um "apagado" falso | T9.2 |
| `GET /providers` | Estado das chaves BYOK: `ready` (OpenAI **e** OpenRouter configuradas), fonte (`db`/`env`), `last4`, `validated_at` e erro de decifra; nunca devolve a chave | BYOK |
| `POST /providers/{provider}/validate` | Valida a chave online (OpenAI `GET /v1/models`, OpenRouter `GET /api/v1/key`) sem guardar nada; 5 tentativas/15 min por utilizador (`429`) | BYOK |
| `PUT /providers/{provider}` | Valida e **só então** guarda a chave cifrada em repouso; `422` chave recusada/de gestão, `503` estado indeterminado ou cofre sem chave-mestra; nunca devolve a chave | BYOK |
| `DELETE /providers/{provider}` | Revoga a chave guardada (`204`, idempotente); o fallback de ambiente volta a valer | BYOK |

**API interna** (`/internal`, token de serviço `EP_SERVICE_TOKEN`, usada só pelo voice-engine):

| Rota | Função | Tarefa |
| :-- | :-- | :-- |
| `GET /sessions/{id}/context` | Prefixo + cauda + perfil + flags | T3.3 |
| `POST /sessions/{id}/turns` | Texto do STT do diálogo + tempos (exibição e telemetria) | T3.3 |
| `POST /utterances` | Upload do WAV + metadados → MinIO + evento | T4.2 |
| `GET /sessions/{id}/utterances/{turn_index}` | Verbatim + words + métricas de um turno gravado; `verbatim_pending: true` se ainda não transcreveu | T4.2, T5.3 |
| `POST /sessions/{id}/end` | Fim da sessão | T3.3 |
| `POST /usage` | Telemetria do worker | T2.3 |
| `GET /providers/keys` | Chaves efetivas dos provedores configurados (`{"keys": {...}}`), resolvidas pelo backend (BD > ambiente); contrato do voice-engine quando o próprio ambiente não tem chave | BYOK |

**Semântica do BYOK (PR #26):** `GET /providers` só devolve `ready: true` com as duas chaves
configuradas — a UI de primeiro arranque não liberta o app enquanto faltar uma. A validação é uma
chamada de metadados, sem tokens de inferência: OpenAI `GET /v1/models`, OpenRouter `GET /api/v1/key`.
Respostas do provedor: 401 → `invalid`; 403 → `forbidden`; 402/429 → `quota`/`rate_limited`;
5xx/timeout → `unreachable`/`timeout`; chave de gestão → `management_key`. O `PUT` valida **antes** de
cifrar; um erro de decifra (chave-mestra mudada) aparece como
`configured: false` + `error` e **nunca** cai em silêncio para o ambiente. Nenhuma resposta devolve a
chave: só `last4`, `key_version` e `validated_at` ficam na tabela. O rate limit (5/15 min) é em
memória e vale para a instância single-tenant de **uma** réplica; reiniciar o backend limpa a janela.

**Contratos que não mudaram:** o `session.audit_complete` fica **inalterado** (mesmo produtor
`audit_tracker`, mesmos `status` e payload) e o `events.yaml` não ganha evento nenhum com o BYOK — a
chave efetiva é resolvida dentro dos consumidores, não anunciada no barramento. O motor de voz é
selecionável entre `live` (GPT-Live, preferido) e `realtime` (fallback); `ep.voice_sessions.engine`
continua a persistir `realtime` para os dois (o `live` é interno do worker). O
`GET /internal/sessions/{id}/utterances/{turn_index}` devolve `metrics=null` quando o `words_json`
não tem timeline utilizável (o caso depois de 26/02/2027, sem a segunda passagem `whisper-1`): o
`transcript_verbatim` continua a ser evidência e os timings nunca são sintetizados.

### 3.8 Fonte única na prática: `roadmap_sync`

- **Blocos canônicos.** Uma linha `<!-- canonical: <caminho> -->` imediatamente antes de um bloco de código faz desse bloco o conteúdo integral do arquivo naquele caminho.
  - O marcador ocupa a linha inteira, começando na coluna 0, e a cerca do bloco vem na linha seguinte.
  - Menções inline à sintaxe, como as desta seção, são ignoradas. O mesmo vale para os marcadores `BEGIN`/`END`.

  Os blocos canônicos são:
  - **§3.5:** SQL do schema `ep`;
  - **§3.6:** `providers.yaml`, `flags.yaml`, rubrica e taxonomia;
  - **§3.7:** `events.yaml`;
  - **Apêndice A:** prompts.
- **Comandos.**
  - `python scripts/roadmap_sync.py --write` regenera todos os arquivos.
  - `python scripts/roadmap_sync.py --check` (no CI) falha se:
    1. algum arquivo gerado divergir do bloco;
    2. houver marcadores `BEGIN/END` desbalanceados;
    3. existir qualquer `.md` versionado fora de `ROADMAP.md` e da lista de markdowns do upstream registrada em §R2.
- **Cabeçalho.** Arquivos gerados em formatos que aceitam comentário (YAML, SQL) levam a linha `GERADO DE ROADMAP.md`. Prompts `.txt` não levam cabeçalho, porque precisam ser byte-idênticos; eles ficam listados no manifesto do script.
- **Seções vivas.** Ficam entre `<!-- BEGIN:<id> -->` e `<!-- END:<id> -->` (R1, R2, R3, R4.x, R5, R6, R7). Cada tarefa só escreve nas seções da sua linha da matriz de posse (§6.3).

### 3.9 Convenções, testes, CI e variáveis

- **Python:** 3.12 (ou a versão do upstream, conforme §R2); FastAPI; Pydantic v2; SQLAlchemy/Alembic no padrão do upstream; `ruff` + `mypy` estrito em `app/ext/`, `packages/` e `services/`; `pytest` + `pytest-asyncio`.
- **Modelos gerados:** `datamodel-code-generator` gera os modelos Pydantic a partir dos JSON Schemas (`packages/contracts/`), e `json-schema-to-typescript` gera os tipos TS (`frontend/src/features/_contracts/`).
- **TypeScript:** modo estrito; uma pasta por feature; `vitest` para unidade e componentes; **Playwright** para E2E (áudio simulado com `--use-file-for-fake-audio-capture`).
- **Pirâmide de testes:**
  1. unidade (rubrica, wrapper FSRS, validadores, normalizadores);
  2. contrato (schemas, eventos, SQL vs. bloco canônico);
  3. integração (Postgres + Redis + MinIO em containers; provedores mockados com fixtures gravadas, ex.: `respx`/`vcrpy`);
  4. evals (golden set com provedores reais e `--budget`);
  5. E2E (`eval/e2e/` offline — ciclo fechado + minigame com provedores falsos, T9.1; Playwright + voice-engine com áudio sintético quando aprovado).
- **Dependência nova (BYOK, PR #26):** `cryptography>=46` em `backend/requirements-ext.txt` para o
  AES-256-GCM do cofre de chaves (`app.ext.providers.crypto`; traz o `hkdf` da derivação da
  chave-mestra). É instalada pela imagem de deploy (`infra/docker/backend.Dockerfile` instala
  `requirements-ext.txt`) e pelos jobs de CI; nenhuma outra dependência de runtime entrou.
- **Dependência nova (avatar Capi, PR #35):** `capi-animation-engine@1.1.0` no `frontend/package.json`
  (peer `react`/`react-dom` já presentes; o `remotion` opcional **não** é instalado, porque o avatar
  importa apenas os subpaths `render/Anchor`, `core/speech/dsp` e `core/timeline/compile`). O
  `@testing-library/dom` foi declarado como devDependency por ser peer obrigatório do
  `@testing-library/react` (o `npm install` normal podava-o da árvore).
- **Atualização do motor (06/12/2026):** `capi-animation-engine@1.3.0`, que traz o lipsync ao vivo
  (`VoiceLipsync`, `mouthFromVoiceMouth`, `<AnchorMic>`). O núcleo foi validado offline contra a
  amostra TTS e áudio real, sem reprodução: latência ≈ −30 ms, silêncio e ruído fecham a boca a zero,
  7,8 mudanças de boca/s e correlação 0,66 entre abertura e RMS. O avatar da conversa mantém o
  classificador de visemes do projeto; só a dependência mudou.
- **CI por PR (`ci.yml`):** lint, tipos, unidade, contrato, integração, `roadmap_sync --check`,
  `validate_schemas`, `lint_content` e o job `secrets` com **duas passagens do gitleaks** (intervalo do
  evento via action + história inteira com o binário 8.24.3 fixado por versão/SHA-256, `fetch-depth: 0`,
  ADR-052); o `secrets` é dependência do `build`, o gate da ruleset. O `postgres` roda a cadeia Alembic
  completa — do head upstream até `0065_ep_provider_credentials` (17 tabelas do schema `ep`, `pg_dump`
  contra o bloco canónico) — e bloqueia o merge; o job usa um `SECRET_KEY` de CI, pelo que a derivação
  da chave-mestra BYOK também é exercitada sem segredo real. **Release:** release-please
  (`initial-version 0.1.0`) e
  `release-from-changelog` criam a tag/release `v*` imutável a partir do `CHANGELOG.md` (ADR-054, §R6).
- **Evals (`evals.yml`):** rodam manualmente ou à noite, nunca por PR, porque custam dinheiro.
- **Variáveis de ambiente** (em `.env.example`, sem valores; exceções anotadas):
  - **BYOK (PR #26):** `OPENAI_API_KEY` e `OPENROUTER_API_KEY` são **opcionais** e só fallback de
    operação — a UI pede e valida as duas no primeiro arranque (plano BYOK §0.8) e o backend guarda-as
    cifradas em `ep.provider_credentials` (BD > ambiente); `OPENAI_BASE_URL`/`OPENROUTER_BASE_URL`
    (hosts fixos do código, não configuráveis pela UI); `EP_BYOK_SECRET` (≥32 caracteres, base64url ou
    UTF-8; vazio → HKDF-SHA256 de `SECRET_KEY`) e `EP_BYOK_VALIDATE_TIMEOUT_S` (10 s).
  - LiveKit: `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`; motor de voz em
    `EP_VOICE_ENGINE=auto|live|realtime|cascade` (voice-engine, default `auto`).
  - MinIO: `MINIO_ENDPOINT`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY`.
  - Serviço interno: `EP_SERVICE_TOKEN`, `EP_BACKEND_INTERNAL_URL`.
  - Do upstream: `POSTGRES_*`, `REDIS_PASSWORD`, `SECRET_KEY` (também material da chave-mestra BYOK
    quando `EP_BYOK_SECRET` está vazio: rodar o `SECRET_KEY` sem `EP_BYOK_SECRET` invalida as chaves
    guardadas — §R6).
  - Chaves de fala dos motores mantidos para forks (não são necessárias no runtime OpenAI+OpenRouter):
    `DEEPGRAM_API_KEY`, `ASSEMBLYAI_API_KEY`, `CARTESIA_API_KEY`, `ELEVENLABS_API_KEY`,
    `AZURE_SPEECH_KEY`, `AZURE_SPEECH_REGION`, `SPEECHACE_API_KEY`. Só um fork que reative o perfil em
    `providers.yaml` (CAPT, cascata, diarização de conversa humana) as usa.
  - Onda 5–6 (ainda não todas em `.env.example`): `EP_FOUR_THREE_TWO_ENGINE`, `EP_FOUR_THREE_TWO_SIGNALS`,
    `EP_FOUR_THREE_TWO_CORRECTIONS` (voice-engine, T5.3); `EP_CAPT_LOCAL_URL` (backend, T6.4) e
    `EP_CAPT_LOCAL_MODEL`, `_DEVICE`, `_LANGUAGE`, `_SERVICE_TOKEN`, `_SAMPLE_RATE`, `_MAX_AUDIO_BYTES`,
    `_MODEL_CACHE_DIR` (serviço opcional); `EP_SESSION_AUDIT_TIMEOUT_S`, `EP_SESSION_AUDIT_POLL_S` (T6.4b);
    `EP_ANKI_ENABLED`, `EP_ANKI_BASE_URL`, `EP_ANKI_API_KEY`, `EP_ANKI_NOTE_TYPE`, `EP_ANKI_DECK`,
    `EP_ANKI_MINING_DECK`, `EP_ANKI_VOCAB_DECK`, `EP_ANKI_TIMEOUT_S`, `EP_ANKI_MAX_RETRIES`,
    `EP_ANKI_EXPORT_ON_CREATE`, `EP_ANKI_IMPORT_REVIEWS` (T7.3).
  - Onda 7 (já em `.env.example`): `EP_EPISODE_ENABLED`, `EP_EPISODE_DUE_CARDS`,
    `EP_EPISODE_TARGET_SECONDS`, `EP_EPISODE_PAUSE_MS`, `EP_EPISODE_SCRIPT_PROFILE`,
    `EP_EPISODE_TTS_PROFILE`, `EP_EPISODE_VOICES`, `EP_EPISODE_DAILY_COST_LIMIT_USD`,
    `EP_EPISODE_NOTES_MAX_CHARS`, `EP_EPISODE_NOTES_LOOKBACK_DAYS`, `EP_EPISODE_MAX_ATTEMPTS`,
    `EP_EPISODE_UTC_OFFSET_H` (T7.4); `EP_DOSSIER_TOP_ERRORS`, `EP_DOSSIER_CLIPS`,
    `EP_DOSSIER_TREND_WEEKS`, `EP_HUMAN_MAX_TURNS`, `EP_HUMAN_MAX_TEXT_CHARS` (T7.5). A onda 8 (T8.1/T8.2) não
    acrescentou variáveis: o otimizador é opcional por import (`fsrs[optimizer]`, não instalado) e o
    painel reusa `EP_FX_BRL_PER_USD`/`EP_SIGNED_URL_TTL_S` já existentes.
  - Onda 9 (já em `.env.example`): `EP_AUDIO_RETENTION_DAYS`, `EP_AUDIO_RETENTION_ENABLED` (T9.2) e as
    variáveis do deploy diário `EP_SITE_ADDRESS`, `EP_ACME_EMAIL`, `EP_HTTP_PORT`, `EP_HTTPS_PORT`,
    `EP_CAPT_LOCAL_PORT`, `EP_CAPT_LOCAL_SERVICE_TOKEN` (perfil `capt`, fork-only). O backup usa um contrato próprio
    (`infra/backup/backup.env.example`, instalado fora do git), não o `.env`.
  - Pós-roadmap (issues #17/#18/#19): `EP_SCHEDULER_ENABLED` (default `true`) e `EP_SCHEDULER_POLL_S`
    (default 30 s) no serviço `scheduler`; a ponte SSE não tem variável nova — usa `EP_EVENT_TRANSPORT`,
    que a liga só com `redis_streams`.
- **Áudio** (ADR-006):
  - Auditoria: WAV PCM16, 16 kHz, mono.
  - Anki e iOS: MP3.
  - Chaves no MinIO: `utterances/{user}/{session}/{utterance}.wav`, `cards/{card}/{variant}_{speed}.mp3`, `takes/{card}/{take}.wav`,
    `takes/drill-shadowing-<digest>-u{user}/...` (drills, com o dono na chave desde a T9.2),
    `scripts/lines/{sha256}.mp3` (linhas do episódio), `episodes/{user}/{day}/episode.mp3`,
    `episodes/{user}/notes/{day}.json`, `dossiers/{user}/{period_key}.json`, `human/{user}/{session}/manifest.json`.
    A retenção da T9.2 só apaga áudio **bruto** (`utterances/` e o áudio de `takes/`, ADR-051); o áudio
    pago/gerado e os documentos derivados são preservados.

---

## 4. O ciclo de insights: conversa → cards + atividades

Este é o coração do que você pediu. O ciclo tem 6 passos e gira em torno do **Grafo de Erros PB→EN + FSRS-6**:

```text
 (1) Conversa real ──► (2) Auditoria paralela ──► (3) Síntese de insights ──► (4) Cards falados + atividades
  anti-bajulação         verbatim + CAPT             grafo de erros PB→EN          3 registros, IPA, áudio nativo
        ▲                                                                                    │
        │                                                                                    ▼
 (6) Reinjeção escondida ◄── (5) Nota objetiva FSRS ◄────────── Retreino oral (falar sem texto + takes 0,75x→1,15x)
```

Conversas **humanas** (italki, Toastmasters, Episoden, reuniões gravadas com consentimento) entram no mesmo ciclo pelo passo 2 (T7.5).

### 4.1 Contrato `SessionInsights` (resumo; o schema completo fica em `content/schemas/session_insights.json`, criado na T1.1)

```jsonc
{
  "session_id": "uuid",
  "summary_pt": "2–3 frases, sem elogio",
  "strengths": [{ "text": "...", "evidence": ["utt_12"] }],            // ≤ 2, factuais
  "error_patterns": [{                                                 // ≤ 3
    "taxonomy": "pro_drop_syntax", "pattern_key": "missing_dummy_it",
    "evidence": [{ "utterance_id": "utt_07", "quote": "is very important to align" }],
    "correction": "It's very important to align...", "explanation_pt": "...",
    "severity": 1, "is_recurring": true, "matched_error_node_id": "uuid|null"
  }],
  "collocations_missed": [{                                            // ≤ 3
    "user_said": "make a fast decision",
    "better": { "casual": "...", "native": "...", "formal": "..." }, "evidence": ["utt_03"]
  }],
  "pragmatic_note": { "situation": "...", "issue": "...", "suggestion": "...", "evidence": ["utt_15"] },
  "pronunciation_findings": [{                                         // SÓ com evidência acústica
    "word": "ship", "expected_ipa": "ʃɪp", "heard_ipa": "ʃip",
    "taxonomy": "vowel_collapse", "source": "azure", "score": 58, "utterance_id": "utt_09"
  }],
  "fluency_metrics": { "wpm": 0, "fillers_per_100w": 0, "mean_length_run": 0, "long_pauses": 0 },
  "cards": [{                                                          // 3–6
    "error_pattern_ref": 0, "prompt_cue_pt": "Recuse o prazo do cliente sem parecer evasivo",
    "target_sentence": "...", "registers": { "casual": "...", "native": "...", "formal": "..." },
    "target_ipa": "...", "pb_trap_tip_pt": "...", "tags": ["work", "negotiation"]
  }],
  "activities": [{                                                     // 2–4
    "type": "minimal_pairs", "title": "...", "why_pt": "...",
    "error_pattern_ref": 0, "payload": {}, "estimated_minutes": 5
  }],
  "suggested_words": [{                                             // ≤ 5; só entram no banco se você aceitar (§4.5)
    "term": "deadline", "reason_pt": "...", "evidence": ["utt_05"]
  }],
  "next_session_focus": ["pattern_key ou card_id para reinjeção"]
}
```

**Regras do sintetizador:**
- **Só evidência:** toda afirmação cita um `utterance_id` com o trecho literal. Citação inválida é rejeitada pelo validador.
- **Pronúncia só com evidência acústica** (Azure, Speechace ou CAPT local). Sem evidência, a lista fica vazia.
- **Deduplicação:** busca híbrida (pgvector HNSW + FTS) nos 10 nós mais próximos. Se houver um nó parecido, incrementa `recurrence_count` em vez de criar outro.
- **Cards:** frase inteira no **seu domínio profissional**, pista situacional em português (não tradução), 3 registros, IPA alvo, dica da armadilha PB e áudio nativo.
- **Sem bajulação:** `strengths` tem no máximo 2 itens, factuais e com evidência.
- **Palavras sugeridas:** até 5, com evidência. São palavras que você não soube, trocou ou disse em português no meio da frase; palavras mal pronunciadas só entram com evidência acústica (v2). Elas vão para o banco (§4.5) apenas quando você aceita no relatório.

### 4.2 Taxonomia PB→EN (`error_nodes.taxonomy`)

| Chave | Mecanismo | Detectável por |
| :-- | :-- | :-- |
| `pb_epenthesis` | [i] inserido em codas/encontros (*sky* → [is'kaj], *-ed* como [id]) | Acústica |
| `pb_palatalization` | /t, d/ + /i/ → [tʃ, dʒ] (*about* → abou[tʃɪ]) | Acústica |
| `vowel_collapse` | /i–ɪ/, /ɛ–æ/, /u–ʊ/ fundidas | Acústica |
| `stress_timing` | Ritmo silábico, sem redução a schwa, acento deslocado | Acústica (prosódia) |
| `pro_drop_syntax` | Sujeito, expletivo (*it*) ou objeto omitidos | Texto (verbatim) |
| `passive_overlap` | Passiva com "se" / sobreposição sintática | Texto |
| `collocation_gap` | Colocação literal ou pouco idiomática | Texto |
| `pragmatic_hedging` | Recusa evasiva ("I'll see if I can"), *hedging* mal calibrado | Texto + contexto |

Novas chaves (ex.: `preposition_choice`, `false_friend`, `tense_aspect`) entram via ADR em §R3 e no bloco canônico `taxonomy/keys.yaml` (§3.6).

### 4.3 Tipos de atividade (`activities.type`)

| Tipo | Pilar | Treina | Formato |
| :-- | :-- | :-- | :-- |
| `minimal_pairs` | Estudo | `vowel_collapse` | HVPT: percepção ABX com ≥4 vozes → produção com nota Azure |
| `shadowing` | Fonética/Fluência | `stress_timing`, `pb_epenthesis`, `pb_palatalization` | Trecho de 60–90 s, 5–8 repetições, grava a última |
| `self_repair_drill` | Estudo | `pro_drop_syntax`, `passive_overlap` | Frases com o padrão + prompts de autorreparo |
| `chunk_drill` | Estudo/Fluência | `collocation_gap` | Blocos formulaicos em contexto, falados |
| `register_rewrite` | Estudo | `collocation_gap`, `pragmatic_hedging` | A mesma ideia em *casual/native/formal* |
| `pragmatics_roleplay` | Produção | `pragmatic_hedging` | Persona adversarial + ato de fala-alvo (recusar, discordar, negociar) |
| `four_three_two` | Fluência | Métricas de fluência | Tema do seu domínio, 4 → 3 → 2 min, tópicos intercalados |
| `mining` | Input | — | Frases "quase entendidas" do asbplayer → cards |
| `word_game` | Estudo | Vocabulário e discriminação auditiva | Minigame de palavras (§4.5): escuta → tradução, com tempo |

### 4.4 Plano diário (60 min, Quatro Pilares)

| Minutos | Pilar | No app (quando existir) | Antes disso (H2) |
| :-- | :-- | :-- | :-- |
| 0–15 | Input e mineração | asbplayer → `mining` + fila de revisão falada (T4.3) | asbplayer + Anki FSRS |
| 15–30 | Fonética, prosódia e vocabulário | Shadowing 10 min + drill dirigido **ou minigame de palavras** 5 min (T6.4, T4.6) | Shadowing no asbplayer + ELSA/BoldVoice |
| 30–45 | Fluência | 4/3/2 (3/2/1 em dia curto) (T5.3) | 4/3/2 gravado no celular |
| 45–60 | Produção e fricção | Role-play adversarial (3 dias/semana; T3.1) | Gemini Live/ChatGPT com o prompt A.7 |
| — | Fricção humana | Dossiê (T7.5) | Episoden, Toastmasters, italki (2 dias + fim de semana) |

### 4.5 Banco de palavras e minigame de escuta

Um jogo curto, para encaixar em 5 minutos, que treina vocabulário e discriminação auditiva (reconhecer o som e o significado). Falar a palavra é um **upgrade opcional** (T6.5). Requisito R9.

**Como as palavras entram no banco (`ep.words`)**
- **Você cadastra** a palavra em inglês. Tradução e nota são opcionais.
- **Sugestões das conversas:** o sintetizador propõe até 5 palavras por sessão (`suggested_words`, §4.1). Elas só entram quando você clica em "Adicionar ao banco" no relatório (T4.4).
- **Mineração:** palavras marcadas no asbplayer ou no Anki entram pela T7.3.
- **Enriquecimento automático** (segundos depois do cadastro; T3.6, prompt A.8):
  - traduções (principal + alternativas aceitas), classe gramatical, IPA, homófonos;
  - frase de exemplo com tradução e alerta de falso cognato;
  - áudio em **≥ 4 vozes e sotaques** (T4.6);
  - pools de distratores **já validados** (T3.6, prompt A.9).
- Se o termo parecer digitado errado ou não for inglês, ele fica em revisão com uma sugestão. Nenhuma palavra é inventada.

**Uma rodada (uma palavra)**

1. **Escuta → palavra.** O áudio toca com uma voz sorteada, e aparecem **4 opções escritas, embaralhadas**: a palavra certa + 3 distratores **parecidos no som ou na grafia**.
   - **De onde vêm os distratores:**
     - pares mínimos típicos de brasileiros: /i–ɪ/ *ship/sheep*, /ɛ–æ/ *bed/bad*, /u–ʊ/ *fool/full*, consoantes finais, *th* → t/f, h/r inicial;
     - vizinhos fonéticos (distância de edição em IPA ≤ 2);
     - vizinhos ortográficos.

     Têm prioridade as palavras do **seu próprio banco**.
   - **Proibido:** homófonos da palavra-alvo (*sea/see*) e variantes de grafia (*color/colour*). Pelo som, seriam respostas indistinguíveis.
   - **Atalhos:** `espaço` repete o áudio; dá para ouvir em 0,75x. Repetir conta no tempo e na nota.
2. **Palavra → tradução.** Aparecem **4 traduções em português, embaralhadas**: a certa + 3 distratores plausíveis.
   - **De onde vêm os distratores:**
     - mesmo campo semântico e mesma classe gramatical;
     - **falsos cognatos** (*actually* ≠ "atualmente", *pretend* ≠ "pretender", *push* ≠ "puxar");
     - as traduções dos distratores da etapa 1.
   - Um validador garante que **só uma opção é correta**: nenhuma tradução aceita da palavra pode virar distrator.
3. **(Opcional, upgrade futuro: T6.5) Fale a palavra.** O CAPT roteirizado (`ReferenceText` = a palavra) mostra o IPA esperado vs. o ouvido, com a dica da taxonomia PB.
   - A nota é **indicativa** e não mexe no agendamento até ser validada. Avaliar uma palavra isolada é o caso menos confiável: Azure por palavra tem r = 0,62 (gráfico K1-2).
4. **Feedback e próxima palavra.**
   - **Acertou as duas etapas:** a próxima palavra entra na hora.
   - **Errou:** o jogo mostra a resposta certa, toca o áudio de novo e exibe IPA, tradução e exemplo. A palavra **volta na mesma partida** depois de 3–5 outras.
   - O feedback é factual (certo ou errado, tempo, recorde), sem elogio genérico.

**Tempo e modos**
- **Cronômetro sempre visível.** O tempo de reação é medido a partir do fim do áudio (etapa 1) ou do aparecimento das opções (etapa 2).
- **Infinito:** você joga até cansar.
- **Contra o relógio:** 60 s ou 120 s; conta as palavras totalmente certas.
- **Recordes pessoais:** palavras por minuto, maior sequência de acertos e tempo de reação mediano, com a tendência ao longo das semanas.

**Por que o que você domina aparece menos (agendamento)**

Cada aparição de uma palavra vira uma revisão no **FSRS-6, preset `words`**, com parâmetros e logs próprios, separados dos cards falados (ADR-011). A nota sai da rubrica canônica `word_game_rubric.yaml` (§3.6):

| Nota | Quando |
| :-- | :-- |
| **Again** | Errou a etapa 1 ou a 2 |
| **Hard** | Acertou, mas devagar (escuta > 4 s ou tradução > 5 s) ou repetiu o áudio ≥ 2 vezes |
| **Good** | Acertou no tempo normal |
| **Easy** | Acertou rápido nas duas etapas (escuta ≤ 1,5 s e tradução ≤ 2 s), sem repetir o áudio |

**Fila de cada partida**, em ordem de prioridade:
1. palavras que voltaram de um erro;
2. palavras **vencidas** (as de menor *retrievability* primeiro);
3. **novas**, até o limite diário;
4. **prática livre** ponderada por (1 − *retrievability*). As fracas aparecem muito; as dominadas aparecem raramente, só numa amostra de checagem de 5%.

A mesma palavra nunca repete a menos de 3 itens de distância.

**Ranking de palavras aprendidas**
- Lista ordenada por domínio: estabilidade FSRS, acerto nas últimas 10 aparições e tempo de reação mediano.
- **Faixas:**
  - **Dominada:** estabilidade ≥ 21 dias;
  - **Consolidando:** 3–21 dias;
  - **Aprendendo:** < 3 dias;
  - **Nova:** ainda não jogada.
- O topo mostra quantas palavras você já domina e quais precisam de atenção. Dá para editar, suspender ou arquivar qualquer palavra.
- O painel (T8.2) mostra a evolução das faixas ao longo do tempo.

**Integrações com o resto do sistema**
- O planejador (T7.1) põe ~5 min de minigame no pilar de estudo nos dias com palavras vencidas ou novas.
- A reinjeção (T4.5) pode, por flag, esconder até 2 palavras "consolidando" na conversa. Usar a palavra corretamente ao falar conta como revisão.
- O custo marginal é de centavos por palavra (enriquecimento + áudio).

**Por que funciona (evidência na Parte III)**
- O treino com múltiplas vozes e pares mínimos (HVPT) tem grande efeito perceptual: g = 1,02 (K1 §1).
- A recuperação ativa com repetição espaçada (FSRS) reduz de 20% a 30% as revisões para a mesma retenção (K1 §1).
- O tempo de reação mede automaticidade, que é o alvo do pilar de fluência (P1).
- **Ressalva honesta:** o jogo treina *reconhecimento*. A produção falada dessas palavras acontece nos cards falados, nas conversas e na reinjeção.

---

## 5. O DAG

### 5.1 Grafo

Nós arredondados são tarefas humanas. A linha pontilhada indica que a tarefa enriquece a outra sem bloqueá-la.

```mermaid
flowchart LR
  subgraph O0["Onda 0 · D1–D3"]
    T01["T0.1 Verificação"]
    T02["T0.2 Fork + mapa do código"]
    T03["T0.3 Sandbox SpeaKoach"]
    T04["T0.4 Conteúdo pedagógico"]
    H1(["👤 H1 Baseline"])
    H2(["👤 H2 Protocolo diário"])
  end
  subgraph O1["Onda 1 · S1"]
    T11["T1.1 Contratos em código"]
    T12["T1.2 Golden set"]
  end
  subgraph O2["Onda 2 · S1–S2"]
    T21["T2.1 Router Dual-Key"]
    T22["T2.2 DB + pgvector"]
    T23["T2.3 Telemetria"]
    T24["T2.4 Prompts + evals"]
  end
  subgraph O3["Onda 3 · S2–S3"]
    T31["T3.1 Tutor integrado"]
    T32["T3.2 FSRS-6"]
    T33["T3.3 Voz Modo A"]
    T34["T3.4 TTS referência"]
    T35["T3.5 Insights v1"]
    T36["T3.6 Banco de palavras"]
  end
  subgraph O4["Onda 4 · S4–S5"]
    T41["T4.1 Modo B Realtime"]
    T42["T4.2 Verbatim + métricas"]
    T43["T4.3 Revisão oral"]
    T44["T4.4 Relatório + Hoje"]
    T45["T4.5 Reinjeção"]
    T46["T4.6 Minigame de palavras"]
  end
  subgraph O5["Onda 5 · S5–S6"]
    T51["T5.1 CAPT Azure"]
    T52["T5.2 Speechace"]
    T53["T5.3 4/3/2 Flows"]
  end
  subgraph O6["Onda 6 · S7–S8"]
    T61["T6.1 Estúdio de Takes"]
    T62["T6.2 Rubrica CAPT→FSRS"]
    T63["T6.3 Insights v2"]
    T64["T6.4 Drills HVPT"]
    T65["T6.5 Pronúncia da palavra (opcional)"]
  end
  subgraph O7["Onda 7 · S9–S10"]
    T71["T7.1 Planejador 4 Pilares"]
    T72["T7.2 CEFR + gates"]
    T73["T7.3 Anki/asbplayer"]
    T74["T7.4 Episódio diário"]
    T75["T7.5 Dossiê humano"]
  end
  subgraph O8["Onda 8 · S11"]
    T81["T8.1 Otimizador FSRS"]
    T82["T8.2 Painel evolução"]
  end
  subgraph O9["Onda 9 · S12"]
    T91["T9.1 E2E + armadilhas"]
    T92["T9.2 Operação"]
  end
  T01 --> T11
  T02 --> T11
  T04 --> T11
  H1 --> T12
  T04 --> T12
  T11 --> T21
  T11 --> T22
  T11 --> T23
  T11 --> T24
  T12 --> T24
  T21 --> T31
  T24 --> T31
  T22 --> T32
  T21 --> T33
  T23 --> T33
  T22 --> T34
  T21 --> T35
  T22 --> T35
  T12 --> T35
  T33 --> T41
  T33 --> T42
  T22 --> T42
  T32 --> T43
  T34 --> T43
  T35 --> T44
  T34 --> T44
  T31 --> T45
  T32 --> T45
  T35 --> T45
  T42 --> T51
  T42 --> T52
  T33 --> T53
  T42 --> T53
  T04 --> T53
  T51 --> T61
  T34 --> T61
  T43 --> T61
  T51 --> T62
  T43 --> T62
  T32 --> T62
  T35 --> T63
  T42 --> T63
  T51 --> T63
  T51 --> T64
  T34 --> T64
  T04 --> T64
  T63 --> T71
  T64 --> T71
  T53 --> T71
  T44 --> T71
  T63 --> T72
  T32 --> T73
  T34 --> T73
  T32 --> T74
  T34 --> T74
  T63 --> T74
  T63 --> T75
  T42 --> T75
  T62 --> T81
  T72 --> T82
  T23 --> T82
  T71 --> T91
  T72 --> T91
  T73 --> T91
  T74 --> T91
  T75 --> T91
  T81 --> T91
  T82 --> T91
  T41 --> T91
  T45 --> T91
  T61 --> T91
  T82 --> T92
  T73 --> T92
  T21 --> T36
  T22 --> T36
  T36 --> T44
  T36 --> T45
  T36 --> T46
  T34 --> T46
  T32 --> T46
  T46 --> T65
  T51 --> T65
  T36 --> T73
  T46 --> T71
  T46 --> T81
  T46 --> T82
  T46 --> T91
  classDef opcional stroke-dasharray: 5 5
  class T65 opcional
  H2 --> H3(["👤 H3 Episoden"])
  H3 --> H4(["👤 H4 Tutor + Toastmasters"])
  T44 --> H5(["👤 H5 Ritual semanal"])
  H1 --> H6(["👤 H6 Re-gravação S4/S8/S12"])
  T75 -.-> H4
```

**Caminho crítico (9 saltos):** `T0.2 → T1.1 → T2.1 → T3.3 → T4.2 → T5.1 → T6.3 → T7.1 → T9.1`. Qualquer atraso nele empurra o fim do projeto.

### 5.2 Tabela de tarefas e status

Esforço: **P** ≤ 1 dia · **M** 2–3 dias · **G** 4–5 dias. Status: ⬜ a fazer · 🟨 em andamento · ✅ pronto.

| ID | Tarefa | Onda | Depende de | Agente | Esf. | Status |
| :-- | :-- | :-: | :-- | :-- | :-: | :-: |
| T0.1 | Verificação de premissas | 0 | — | pesquisador | M | ✅ |
| T0.2 | Fork + subir FreeLingo + mapa do código (§R2) | 0 | — | infra | M | ✅ |
| T0.3 | Sandbox SpeaKoach + avaliação | 0 | — | infra + 👤 | P | ⬜ |
| T0.4 | Conteúdo pedagógico base | 0 | — | pedagogo | G | ✅ |
| T1.1 | Contratos em código + CI de fonte única | 1 | T0.1, T0.2, T0.4 | arquiteto | M | ✅ |
| T1.2 | Golden set de avaliação | 1 | H1, T0.4 | qa | M | 🟨 |
| T2.1 | Roteador Dual-Key (`llm_router`) | 2 | T1.1 | backend | M | ✅ |
| T2.2 | Migrações DB + pgvector | 2 | T1.1 | backend | M | ✅ |
| T2.3 | Telemetria de latência e custo | 2 | T1.1 | backend | M | ✅ |
| T2.4 | Prompts do tutor + suíte de evals | 2 | T1.1, T1.2 | pedagogo + qa | M | ✅ |
| T3.1 | Tutor anti-bajulação integrado + ferramentas agênticas | 3 | T2.1, T2.4 | backend | M | ✅ |
| T3.2 | Motor FSRS-6 (substitui SM-2) | 3 | T2.2 | backend | M | ✅ |
| T3.3 | Voice-engine Modo A (LiveKit + Pipecat) | 3 | T2.1, T2.3 | voz | G | ✅ |
| T3.4 | TTS de referência + cache de áudio | 3 | T2.2 | voz | P | ✅ |
| T3.5 | Sintetizador de insights v1 (texto) | 3 | T2.1, T2.2, T1.2 | backend + pedagogo | G | ✅ |
| T3.6 | Banco de palavras + enriquecimento + distratores | 3 | T2.1, T2.2 | backend + pedagogo | M | ✅ |
| T4.1 | Modo B full-duplex (gpt-realtime-2.1) | 4 | T3.3 | voz | M | ✅ |
| T4.2 | Bifurcação + verbatim + métricas de fluência | 4 | T3.3, T2.2 | voz | G | ✅ |
| T4.3 | Fila de revisão oral v1 | 4 | T3.2, T3.4 | frontend | M | ✅ |
| T4.4 | Relatório da sessão + tela "Hoje" v1 | 4 | T3.5, T3.4, T3.6 | frontend | M | ✅ |
| T4.5 | Reinjeção espontânea | 4 | T3.1, T3.2, T3.5, T3.6 | backend | M | ✅ |
| T4.6 | Minigame de palavras (escuta → tradução, tempo, ranking) | 4 | T3.6, T3.4, T3.2 | frontend + backend | G | ✅ |
| T5.1 | CAPT Azure (worker) | 5 | T4.2 | fonetica | G | ✅ |
| T5.2 | Speechace v9 (flag `ultra`) | 5 | T4.2 | fonetica | M | ✅ |
| T5.3 | Modo 4/3/2 em Pipecat Flows | 5 | T3.3, T4.2, T0.4 | voz + pedagogo | G | ✅ |
| T6.1 | Estúdio de Takes | 6 | T5.1, T3.4, T4.3 | frontend | G | ✅ |
| T6.2 | Rubrica CAPT→FSRS automática | 6 | T5.1, T4.3, T3.2 | backend | M | ✅ |
| T6.3 | Sintetizador de insights v2 (multimodal) | 6 | T3.5, T4.2, T5.1 | backend + pedagogo | G | ✅ |
| T6.4 | Drills: shadowing + pares mínimos HVPT | 6 | T5.1, T3.4, T0.4 | frontend + voz | G | ✅ |
| T6.4b | Gap-filler: produtor de `session.audit_complete` (`audit_tracker`) | 6 | T6.3 | backend | P | ✅ |
| T6.5 | Upgrade opcional: pronúncia da palavra no minigame | 6 | T4.6, T5.1 | fonetica + frontend | M | ✅ |
| T7.1 | Planejador de atividades (Quatro Pilares) | 7 | T6.3, T6.4, T5.3, T4.4, T4.6 | backend + pedagogo | G | ✅ |
| T7.2 | Evolução CEFR: snapshots + *mastery gates* | 7 | T6.3 | backend | M | ✅ |
| T7.3 | Ponte Anki + asbplayer *(por prioridade; o DAG permitiria a Onda 4)* | 7 | T3.2, T3.4, T3.6 | backend | M | ✅ |
| T7.4 | Episódio diário em áudio | 7 | T3.2, T3.4, T6.3 | voz + backend | M | ✅ |
| T7.5 | Dossiê para tutor humano + conversas humanas no ciclo | 7 | T6.3, T4.2 | backend + frontend | M | ✅ |
| T8.1 | Otimizador FSRS pessoal | 8 | T6.2, T4.6 | backend | M | ✅ |
| T8.2 | Painel de evolução + auditoria mensal | 8 | T7.2, T2.3, T4.6 | frontend + backend | G | ✅ |
| T9.1 | E2E do ciclo fechado + checklist de armadilhas | 9 | T4.1, T4.5, T4.6, T6.1, T7.1–T7.5, T8.1, T8.2 | qa | G | ✅ |
| T9.2 | Operação: backup, privacidade, custos, runbook | 9 | T8.2, T7.3 | infra | M | ✅ |
| H1 | 👤 Baseline + metas | 0 | — | você | P | ⬜ |
| H2 | 👤 Protocolo diário com ferramentas prontas | 0 → contínuo | — | você | — | ⬜ |
| H3 | 👤 Episoden 3×/semana | 2 → contínuo | H2 | você | — | ⬜ |
| H4 | 👤 Tutor CELTA/DELTA + Toastmasters | 4 → contínuo | H3 (T7.5 enriquece) | você | — | ⬜ |
| H5 | 👤 Ritual semanal de revisão | 4 → contínuo | T4.4 | você | — | ⬜ |
| H6 | 👤 Re-gravação do baseline (S4, S8, S12) | 4, 6, 9 | H1 | você | P | ⬜ |

#### Bloqueios de ambiente, pessoa e infraestrutura (atualizado em 05/12/2026)

O que abaixo está pendente **não é trabalho de agente**: são bloqueios de ambiente ou de pessoa (você) ou
falhas herdadas do fork, declarados para a §5.2 não parecer mais verde do que é. **Resolvido depois da
T9.2:** a migração BYOK (PR #26) fechou a costura JWT (issue #16) e passou as chaves de provedor para o
ecrã BYOK validado; as issues **#17** (ponte SSE), **#18** (scheduler dos ticks) e **#19** (reagendamento
FSRS na ativação) fecharam nos PRs #32, #31 e #33. Os itens abaixo são os que continuam pendentes.

- **T0.3 (Docker/WSL):** o host Windows do autor não tem Docker Desktop nem distro WSL; `docker compose up`
  não roda, `espeak-ng`/torch não estão instalados e as **3 sessões humanas de 5 min** + a cronometragem do
  take de runtime não podem ser executadas por um agente. A avaliação estática foi feita (§R4.2:
  inventário, licenças, alinhador numpy validado, 37 ficheiros compilam); os comandos exatos que **você**
  deve rodar estão em `.work/roadmap/T0.3.md` (git-ignored).
- **T1.2/H1/H6 (golden set):** o scaffold e os avaliadores estão completos, mas as **30 gravações humanas** do
  manifesto não existem (nem as re-gravações H6). Por isso todo avaliador `--live` reporta `SKIP`/`not
  measured` — nunca 0%; a T9.1 não mediu p50/p95 nem custo/h reais (issue #20).
- **H2/H3/H4 (rotina humana):** o protocolo diário (H2), as sessões Episoden 3×/semana (H3) e o tutor
  CELTA/DELTA + Toastmasters (H4) **não começaram**: a §7 T9.1 encontrou H3/H4 com 4 itens desmarcados e a
  §R7 vazia. O suporte está ativo (calendário humano no planejador, rotas `/api/ext/human` e
  `/api/ext/dossier`), mas a rotina é sua — a armadilha 6 da §R4.6 fica **PENDENTE (humano)** até começar.
- **Chaves BYOK (você):** já **não** são bloqueio de arranque de software — o primeiro login abre
  **Configurações › Chaves de IA**, você cola uma chave OpenAI e uma OpenRouter, o backend valida-as
  online e guarda-as cifradas (ADR-055/ADR-056/ADR-057). O que continua humano é **fornecê-las** (contas
  com saldo) e aceitar o custo; até lá todas as medições live continuam `SKIP`/"a medir", nunca 0%:
  verbatim/F1, GPT-Live (handshake, latência, p50/p95), TTS e vozes, insights v2, custo/h, **auditoria
  CEFR mensal** (T8.2: sem perfil LLM o job sai `no_provider_key`/`SKIP`), **áudio real do episódio**
  (T7.4), **fit real do FSRS** (T8.1) e as gravações H1 (issue #20). Sem as duas chaves o app não liberta
  — é o gate do BYOK, não uma avaria.
- **CAPT/pronúncia desligado por desenho (não é bug):** a OpenAI e a OpenRouter não têm avaliação de
  pronúncia acústica (dossiê Q7/A3), por isso `capt_primary`/`capt_cefr`/`capt_local` ficam `provider:
  none` e a pronúncia é reportada **não medida** (ADR-062, P3/R3). O HVPT e as métricas de entrega
  medidas (WPM, pausas por VAD, fillers) continuam; ligar o CAPT exige um terceiro provedor/serviço local
  e uma nova decisão §R3 — não é uma regressão desta migração.
- **Funcionalidades fora do runtime OpenAI+OpenRouter:** a diarização da conversa humana por áudio
  (`human_ingest`) e a cascata Modo A continuam a usar os adaptadores AssemblyAI/Deepgram/Cartesia
  mantidos para forks. Sem essas chaves, use os modos `form`/`transcript` do upload humano e o motor
  full-duplex (`live`/`realtime`); o resto do ciclo não depende delas.
- **FSRS real (T8.1):** o extra opcional `fsrs[optimizer]` (torch/pandas/tqdm) não está instalado; o job
  reporta `optimizer_unavailable`, mantém os pesos padrão da biblioteca e não ativa nada. O primeiro ajuste
  real exige ≥ 640 revisões inter-dias do aluno — nenhuma promoção/rollback com dados reais foi exercitada.
  O reagendamento dos cards existentes sob os pesos novos foi implementado na **issue #19**/ADR-066
  (replay com `Scheduler.reschedule_card`, incluindo os caminhos de rollback), mas continua **não
  exercitado com dados reais** (sem o extra `optimizer` e sem as 640 revisões).
- **Anki/asbplayer:** a verificação manual com Anki real (AnkiConnect no desktop, revisão no celular,
  asbplayer no vídeo) não foi feita — a máquina não tem Anki nem Docker; o passo a passo está na §R6.
- **Infra herdada do upstream (não bloqueia o release):** o workflow upstream `Build and publish Docker
  images` falha em **todo** push a `main` porque tenta publicar em `ghcr.io/artcc/*` com o token do fork
  (sem permissão no pacote do upstream) — **decisão: não tocar** (mantém o merge barato). O gate de commits
  convencionais que falhava no push a `main` foi corrigido na **PR #23**
  (`fix/ci-build-conventional-range`): o `BASE_SHA` resolve para o `base.sha` do PR em PRs e para o
  `before` do evento em pushes, e o CI do push `8f207a22` (run `46824977242`) passou **por inteiro**. O
  deploy do fork é o compose da §R6 e o release é release-please/release-from-changelog (`v0.1.0` released
  em 02/12/2026).
- **O que um agente NÃO pode fazer:** instalar Docker/WSL ou dependências de sistema; gravar áudio humano;
  decidir custo/licença de provedor; validar comportamento real de provedor sem chave. **O que você deve
  fornecer:** as duas chaves BYOK (OpenAI e OpenRouter, no ecrã do primeiro login), as gravações H1/H6
  (incluindo as etiquetadas para a comparação baseline H1 × H6 do painel) e, se quiser o runtime dockerizado
  local, Docker Desktop + WSL 2 (T0.3); iniciar a rotina H2/H3/H4.

### 5.3 Calendário e marcos

| Onda | Quando | O que você ganha ao fim da onda | Fase em K2 §4 |
| :-: | :-- | :-- | :-- |
| 0 | D1–D3 (01–03/12/2026) | FreeLingo no ar, premissas verificadas, estudo diário começado | Fase 0 |
| 1 | S1 | Contratos fechados; golden set com a sua voz | Fase 1 |
| 2 | S1–S2 | OpenRouter + OpenAI lado a lado; tutor anti-bajulação aprovado nos evals | Fase 1 |
| 3 | S2–S3 | **1º ciclo completo:** conversa → insights → cards com áudio (ainda só pelo texto); banco de palavras | Fases 2 e 4 (antecipada) |
| 4 | S4–S5 | Voz de elite (A/B), transcrição literal, revisão oral, reinjeção, **minigame de palavras** | Fases 2 e 4 |
| 5 | S5–S6 | Pronúncia medida objetivamente; 4/3/2 guiado | Fases 3 e 4 |
| 6 | S7–S8 | Estúdio de Takes, nota FSRS automática, insights com evidência acústica, drills, pronúncia da palavra (opcional) | Fases 3 e 4 |
| 7 | S9–S10 | Plano diário automático, CEFR semanal, Anki, episódio diário, dossiê | Fase 5 |
| 8 | S11 | FSRS calibrado em você; painel de evolução | Fase 5 |
| 9 | S12 (~fim de fev/2027) | Ciclo fechado testado ponta a ponta; operação estável | Fase 5 |

> Diferença em relação a K2 §4: **o FSRS e o sintetizador de insights foram antecipados para a Onda 3.** Eles não dependem do motor de voz de elite, e "conversa → insights → cards" é a sua prioridade. Natal e Ano-Novo podem deslocar o calendário em ~1 semana.

---

## 6. Paralelização de agentes

### 6.1 Modelo de execução

- **Orquestrador.** Uma sessão principal do Claude Code (ou você) que:
  - lê a §5.2 e escolhe as tarefas prontas;
  - lança **um subagente por tarefa**;
  - revisa o resultado de forma independente;
  - faz o merge;
  - atualiza o ROADMAP (§5.2 status e §R5).
- **Subagente.** Recebe o Preâmbulo (§7.2) + o prompt da tarefa. Trabalha num **git worktree** próprio (`../ep-wt/<ID>`, branch `feat/<ID>-<slug>`) e só toca os caminhos e as seções da sua linha na matriz de posse (§6.3). Termina com o relatório do item 12 do preâmbulo.
- **Dois modos de agendamento:**
  - **Barreira por onda** (padrão nas Ondas 0–2): a Onda N+1 só começa quando todas as tarefas da Onda N passaram no gate de integração (§6.2). É mais seguro enquanto os contratos estão nascendo.
  - **Fila de prontidão** (a partir da Onda 3): uma tarefa começa assim que **as suas** dependências estão ✅, mesmo que outras tarefas da onda anterior ainda estejam abertas. O gate passa a rodar a cada merge. É mais rápido, e o DAG garante a ordem.
- **Teto de concorrência: 5 subagentes simultâneos.** Custo, carga de revisão e risco de conflito crescem com a largura. As Ondas 3 e 4 têm 6 tarefas cada; com o teto, uma delas espera a primeira vaga.
- **Contratos primeiro.** Tudo que é compartilhado nasce nas Ondas 1–2 a partir dos blocos canônicos da §3: schema `ep`, eventos, configs, JSON Schemas e `llm_router`. As ondas seguintes programam contra contratos estáveis e testam com mocks e fixtures; ninguém espera a implementação do vizinho.
- **Pré-aquecimento (opcional).** Na fila de prontidão, o agente de uma tarefa cujas dependências estão quase prontas pode **ler** o código e escrever testes contra o contrato, mas só abre PR depois que as dependências estiverem ✅.

### 6.2 Largura, conflitos e gates por onda

| Onda | Tarefas em paralelo | Largura | Pontos de conflito e regra | Gate de integração |
| :-: | :-- | :-: | :-- | :-- |
| 0 | T0.1, T0.2, T0.3, T0.4 (+ H1, H2) | 4 | A T0.2 cria o repositório e **é mergeada primeiro**. As outras gravam só no ROADMAP (R1, R4.2) ou em `content/`. | FreeLingo sobe; §R1 e §R2 preenchidas; `lint_content` verde |
| 1 | T1.1, T1.2 | 2 | A T1.1 é dona dos contratos e da CI; a T1.2, só de `eval/`. | `roadmap_sync --check` + `validate_schemas` verdes; golden set com ≥ 30 amostras |
| 2 | T2.1, T2.2, T2.3, T2.4 | 4 | `docker-compose.override.yml`: só a T2.2. Registro de routers: 1 linha por tarefa. | Testes de unidade + integração; evals de prompt ≥ 90% |
| 3 | T3.1, T3.2, T3.3, T3.4, T3.5, T3.6 | 6 (teto 5: uma espera) | A T3.1 (tutor) e a T3.5 (insights) ficam em pastas separadas. A T3.3 é um serviço próprio. A T3.6 é dona de `words/{bank,enrichment,distractors,lexicon}.py`. | E2E em texto: sessão → insights → card com áudio; palavra cadastrada fica `ready` com distratores validados |
| 4 | T4.1, T4.2, T4.3, T4.4, T4.5, T4.6 | 6 (teto 5: uma espera) | A T4.1 e a T4.2 dividem o voice-engine em arquivos distintos (`mode_b_realtime.py` × `fork.py`). A T4.3, a T4.4 e a T4.6 ficam em features distintas; a T4.6 só toca `words/{audio,game,selection,rating,ranking}.py`. | Latência A < 800 ms, B < 500 ms; preservação de erros ≥ 90%; minigame jogável de ponta a ponta |
| 5 | T5.1, T5.2, T5.3 | 3 | O normalizador CAPT é da T5.1; a T5.2 só adiciona o adaptador Speechace. | CAPT ≥ 70% no golden set |
| 6 | T6.1, T6.2, T6.3, T6.4, T6.5 | 5 | `frontend/src/features/_shared/audio/` é da T6.1; a T6.4 e a T6.5 só importam. A T6.5 é opcional. | Nota objetiva no ciclo + insights v2 nas metas |
| 7 | T7.1, T7.2, T7.3, T7.4, T7.5 | 5 | A T7.1 e a T7.4 só **leem** cards e atividades. | Plano diário gerado; Anki ida e volta; dossiê exportado |
| 8 | T8.1, T8.2 | 2 | — | Otimizador com rollback; painel completo |
| 9 | T9.1, T9.2 | 2 | — | E2E do ciclo + checklist + restauração de backup |

São 39 tarefas de agente (a T6.5 é opcional), com largura média de 3,9. O caminho crítico tem 9 saltos (§5.1). Com fila de prontidão e 5 agentes, o tempo total é dominado pelo caminho crítico, não pela soma das tarefas.

### 6.3 Matriz de posse de arquivos e seções

Um agente só altera o que está na sua linha. O resto é leitura.

| Tarefa | Pode alterar (código e dados) | Escreve no ROADMAP |
| :-- | :-- | :-- |
| T0.1 | — | R1 |
| T0.2 | Raiz do git, `.gitignore`, `.env.example`, `infra/caddy/` | R2, R6 (comandos de dev) |
| T0.3 | `sandbox/` (gitignored) | R4.2 |
| T0.4 | `content/{taxonomy/pb_en.yaml, protocols/, drills/, scenarios/, personas.yaml}`, `content/schemas/content_*.json`, `scripts/lint_content.py` | — (propõe ajustes de blocos canônicos via R3) |
| T1.1 | `packages/contracts/`, `content/schemas/{acoustic_evidence,session_insights,spoken_card,activity,review_result}.json`, arquivos gerados, `scripts/{roadmap_sync,validate_schemas}.py`, `.github/workflows/ci.yml`, esqueletos (`backend/app/ext/{api,events}/`, `services/voice-engine/`, `packages/llm_router/`), `docker-compose.override.yml` (esqueleto), `THIRD_PARTY_NOTICES.txt` | R3; blocos canônicos (ajustes pós-§R2) |
| T1.2 | `eval/` (exceto `prompt_evals/` e `e2e/`) | R4.3 |
| T2.1 | `packages/llm_router/`, seletor de motor em `frontend/src/features/session/` | R4.1 (cache hit) |
| T2.2 | `backend/app/ext/db/`, migrações `ep_*`, `docker-compose.override.yml` (pgvector, minio) | — |
| T2.3 | `backend/app/ext/telemetry/`, `scripts/usage_report.py`, rota `/usage` | — |
| T2.4 | `eval/prompt_evals/`, `eval/eval_prompts.py`, `.github/workflows/evals.yml` | Apêndice A (A.1, A.1b, A.2), R4.5 |
| T3.1 | `backend/app/ext/tutor/`, persona/cenário em `features/session/`, costuras do tutor upstream (R2) | — |
| T3.2 | `backend/app/ext/srs/` (menos `optimizer.py`), costura do SM-2 (R2) | R3 (migração SM-2) |
| T3.3 | `services/voice-engine/` (menos `mode_b_realtime.py`, `fork.py` e `flows/`), cliente LiveKit em `features/session/`, `backend/app/ext/api/{sessions,internal}.py`, `infra/livekit/` | R4.1 |
| T3.4 | `backend/app/ext/tts/` | — |
| T3.5 | `backend/app/ext/insights/` (v1), `eval/eval_synthesizer.py` | Apêndice A.3, R4.3 |
| T3.6 | `backend/app/ext/words/{bank,enrichment,distractors,lexicon}.py`, `backend/app/ext/api/words.py`, `content/lexicon/` | Apêndice A.8, A.9 |
| T4.1 | `services/voice-engine/pipelines/mode_b_realtime.py` | R4.1 |
| T4.2 | `services/voice-engine/pipelines/fork.py`, `backend/app/ext/verbatim/`, `backend/app/ext/api/stream.py`, `eval/eval_verbatim.py` | R4.3 |
| T4.3 | `frontend/src/features/review/`, `backend/app/ext/grading/semantic.py` | Apêndice A.4 |
| T4.4 | `frontend/src/features/{session-report,today}/` | — |
| T4.5 | `backend/app/ext/reinjection/` | — |
| T4.6 | `frontend/src/features/words/`, `backend/app/ext/words/{audio,game,selection,rating,ranking}.py`, `backend/app/ext/api/word_game.py` | R4.7 |
| T5.1 | `backend/app/ext/capt/{azure,normalize,taxonomy_map,sync_takes}.py`, `eval/eval_capt.py` | R4.4 |
| T5.2 | `backend/app/ext/capt/speechace.py` | R4.4 |
| T5.3 | `services/voice-engine/flows/`, `frontend/src/features/fluency-432/` | — |
| T6.1 | `frontend/src/features/{studio,_shared/audio}/`, `backend/app/ext/api/takes.py` | — |
| T6.2 | `backend/app/ext/grading/rubric.py` | — |
| T6.3 | `backend/app/ext/insights/` (v2) | Apêndice A.3, R4.3 |
| T6.4 | `frontend/src/features/drills/`, `services/capt-local/` | — |
| T6.5 | `backend/app/ext/words/pronounce.py`, `frontend/src/features/words/game/pronounce/` | R4.7 |
| T7.1 | `backend/app/ext/planner/`, `frontend/src/features/today/` (v2) | Apêndice A.5 |
| T7.2 | `backend/app/ext/cefr/{snapshot,gates,index}.py` | R3 (rubrica CEFR própria) |
| T7.3 | `backend/app/ext/integrations/anki/` | R6 (setup Anki/asbplayer) |
| T7.4 | `backend/app/ext/integrations/episode/` | — |
| T7.5 | `backend/app/ext/integrations/dossier/`, `frontend/src/features/human/` | — |
| T8.1 | `backend/app/ext/srs/optimizer.py` | R4.6 (calibração) |
| T8.2 | `frontend/src/features/progress/`, `backend/app/ext/cefr/audit.py` | Apêndice A.6 |
| T9.1 | `eval/e2e/`, `backend/tests_ext/test_e2e_closed_loop.py` | R4.1 (final), R4.6 |
| T9.2 | `infra/backup/`, deploy no `docker-compose.override.yml` + `infra/{docker,caddy}/` + `services/capt-local/Dockerfile` + `.dockerignore`, `.gitleaks.toml` + job `secrets`, e a exceção documentada em `backend/app/ext/privacy/` + `api/privacy.py` (retenção + "apagar meus áudios"; 1 router na costura, 1 grupo de workers, 1 campo em settings, métodos aditivos em `tts/cache.py`) | R6 |
| Orquestrador | Merges, lockfiles, resolução nos arquivos de costura | §5.2 (status), R5 |

**Arquivos de costura** (compartilhados; todos *append-only*, para que conflitos sejam triviais):
- `backend/app/ext/api/__init__.py`: uma linha de registro de router por tarefa.
- Navegação do frontend: um item por feature.
- `THIRD_PARTY_NOTICES.txt`: um bloco por doador.
- `.env.example`: uma variável por linha.
- Dependências (`pyproject.toml`, `package.json`): cada tarefa adiciona as suas; o orquestrador regenera os lockfiles no merge.
- **Alembic:** só a T2.2 cria migrações `ep_*`. Mudança posterior de schema exige §R3 + migração própria + `alembic merge heads` validado no gate.
- **ROADMAP.md:** cada agente edita só dentro dos seus marcadores; a §5.2 e a §R5 são exclusivas do orquestrador.

### 6.4 Protocolo de integração (merge)

1. O agente conclui e abre o PR com a checklist e a evidência (item 12 do preâmbulo).
2. O orquestrador, ou um subagente revisor que **não** viu a implementação, verifica os critérios de forma independente: reexecuta os testes e confere a evidência.
3. **Ordem de merge dentro da onda:** contratos/infra → backend → serviços → frontend. Isso minimiza retrabalho. O merge é *squash*.
4. Depois de cada merge, as branches abertas são atualizadas com `git merge main` (sem rebase), e o gate (§6.2) roda de novo.
5. Conflitos nos arquivos de costura são resolvidos pelo orquestrador (são append-only por desenho).
6. O orquestrador marca ✅ na §5.2 e acrescenta a entrada da tarefa em §R5 (ID, PR, data, evidência resumida, desvios).

### 6.5 Falhas, humano no circuito e custo

- **Critério de aceite falhou:** o agente tem 1 nova tentativa, com o relatório da falha anexado ao prompt. Se falhar de novo, a tarefa é escalada para você. As dependentes ficam bloqueadas; o resto da fila de prontidão segue.
- **Tarefas que precisam de você** (T0.3 sessões de teste, T1.2 gravações, T7.3 teste manual com o Anki): o agente prepara tudo, faz o pedido e **para**. O orquestrador te avisa e retoma quando você responder.
- **Custo dos agentes:** evals com provedores reais só nas tarefas que pedem isso, sempre com orçamento (`--budget`) e no `evals.yml`, nunca no CI de cada PR. O teto mensal da §3.6 vale também para os testes `live`.

### 6.6 Como disparar uma onda no Claude Code

```text
Você é o orquestrador do projeto english-project. Leia ROADMAP.md §5.2, §6 e §7.
Execute a Onda <N> no modo <barreira | fila de prontidão>:
1. Liste as tarefas da onda cujas dependências estão todas ✅ na §5.2.
2. Para cada uma, lance um subagente com isolation "worktree", passando o Preâmbulo (§7.2) + o prompt da tarefa (§7).
   No máximo 5 ao mesmo tempo.
3. A cada resultado: verifique os critérios de aceite de forma independente (rode os testes), faça o merge na ordem
   da §6.4, atualize a §5.2 e a §R5 do ROADMAP e rode o gate da onda (§6.2).
4. Se uma tarefa precisar do usuário, pare essa tarefa e liste o pedido. Se o gate falhar, registre a correção como
   pendência em §R5 e não avance.
5. Termine com: tarefas concluídas, bloqueios, pedidos pendentes ao usuário e custo gasto.
```

Para uma orquestração determinística com várias tarefas de uma vez, você pode pedir explicitamente ao Claude Code: *"use a workflow para executar a Onda N do ROADMAP"*. A ferramenta de workflow só é usada quando você pede.

### 6.7 Paralelismo em runtime (agentes dentro do app)

O app também roda vários agentes em paralelo, separados pelas três trilhas (§3.1):

| Agente de runtime | Trilha | Disparo | Concorrência | Meta |
| :-- | :-- | :-- | :-- | :-- |
| Tutor (Modo A/B) — A.1/A.1b | 1 · diálogo | Cada turno | 1 por sessão | p50 < 800 ms (A) / < 500 ms (B) |
| Verbatim (AssemblyAI) | 2 · auditoria | `utterance.recorded` | N workers (consumer group) | Segundos; fora do caminho crítico |
| CAPT (Azure / Speechace / local) | 2 · auditoria | `verbatim_ready` ou *take* | N workers; *takes* síncronos | < 2 s p50 por *take* |
| Detector de reinjeção | 2 → 3 | `verbatim_ready` | N workers | Segundos |
| Sintetizador de insights — A.3 | 3 · memória | `session.ended` / `audit_complete` | 1 por sessão | < 1 min após o fim |
| Avaliador semântico — A.4 | 3 · memória | Revisão oral | Por requisição | < 2 s |
| Planejador — A.5 | 3 · memória | `daily.tick` | 1 por dia | — |
| Episódio diário | 3 · memória | `daily.tick` | 1 por dia | — |
| Auditor CEFR — A.6 | 3 · memória | Mensal | N modelos em paralelo + 1 juiz | — |
| Enriquecedor de palavras — A.8 | 3 · memória | `word.created` | N workers | < 30 s até a palavra ficar jogável |
| Gerador e validador de distratores — A.9 | 3 · memória | `word.enriched` | N workers | Idem; 0 conjuntos com duas respostas certas |
| Seletor e nota do minigame (código, sem LLM) | — | Cada resposta | Por requisição | < 100 ms por item |

---

## 7. Tarefas por onda

### 7.1 Perfis de agente

| Perfil | Foco | Não faz |
| :-- | :-- | :-- |
| `pesquisador` | Verificação factual em fontes primárias (GitHub, docs oficiais, páginas de preço) | Não altera código |
| `arquiteto` | Contratos, ADRs, JSON Schemas, configs, esqueletos | Não implementa features |
| `infra` | Docker, proxy/HTTPS, deploy, backups, segredos | Não altera regras de negócio |
| `backend` | FastAPI, workers, banco, FSRS, roteador LLM, sintetizador | — |
| `voz` | Pipecat, LiveKit, STT/TTS, latência, *barge-in* | — |
| `fonetica` | Azure PA, Speechace, CAPT local, IPA, normalização de evidência | — |
| `frontend` | Next.js, UX de estudo, acessibilidade, Playwright | Não chama provedores direto do navegador |
| `pedagogo` | Prompts de runtime, taxonomia, rubricas, protocolos (SLA para brasileiros) | — |
| `qa` | Golden set, evals de prompt, E2E, relatórios de qualidade | — |

### 7.2 Preâmbulo comum (vai antes de todo prompt de tarefa)

```text
Você é um agente de engenharia no projeto "english-project": um sistema BYOK pessoal para um brasileiro B2 chegar ao C1
em conversação. O repositório é um fork privado de artcc/freelingo (upstream).
FONTE ÚNICA DE VERDADE: ROADMAP.md. Antes de mudar qualquer coisa, leia nele:
- §2 (decisões), §3 (arquitetura de código), §4 (ciclo de insights) e §6 (paralelização e matriz de posse);
- a sua tarefa na §7;
- os registros §R1 (verificação), §R2 (mapa do código real) e §R3 (decisões).
A Parte III (K1, K2) é a pesquisa de base: consulte as seções que a sua tarefa cita.
REGRAS:
1. Só altere os caminhos e as seções do ROADMAP da SUA linha na matriz de posse (§6.3). No ROADMAP, escreva só entre os
   marcadores <!-- BEGIN:<id> --> e <!-- END:<id> --> das suas seções. Nunca edite a §5.2 nem a §R5 (são do orquestrador).
2. NÃO crie arquivos .md. Documentação vai para a seção do ROADMAP indicada. Dados vão em YAML/JSON. Prompts são .txt
   gerados do Apêndice A.
3. Blocos <!-- canonical --> do ROADMAP (schema ep, eventos, configs, rubrica, taxonomia, prompts) são lei. Para mudar um:
   nova entrada em §R3 + edição do bloco + `python scripts/roadmap_sync.py --write`, e PARE para revisão humana
   (exceção: os blocos do Apêndice A que a sua linha da §6.3 permite iterar).
4. Chaves de API só no backend e nos serviços, via .env/settings. Nunca no frontend, em logs ou no git.
5. IDs de modelo, provedores, limiares e preços vêm de config/providers.yaml e config/flags.yaml (gerados do ROADMAP).
   Nada hardcoded.
6. Todo provedor pago fica atrás de feature flag e registra custo e latência na telemetria (T2.3), quando existir.
7. Licenças: só copie código MIT/Apache/BSD, com atribuição em THIRD_PARTY_NOTICES.txt. local-ai-english-tutor (sem
   licença) e Sotto (PolyForm NC) são SÓ referência conceitual: não copie código deles.
8. Proibido usar tts-1, tts-1-hd, gpt-4o-mini-tts, whisper-1 ou gpt-4o-*-transcribe* (desligados em 2027).
9. Pedagogia: o LLM nunca julga pronúncia sem evidência acústica; a transcrição do diálogo nunca vira evidência de erro;
   nada de elogio genérico na UI ou nos prompts.
10. Escreva testes (pytest; vitest + Playwright). Antes de concluir, rode a suíte inteira e `roadmap_sync.py --check`;
    os dois têm de passar.
11. Trabalhe só na sua worktree/branch feat/<ID>-<slug>. Commits pequenos e convencionais. Abra um PR ao terminar.
12. Termine respondendo com:
    (a) arquivos alterados;
    (b) como testar manualmente;
    (c) a checklist de critérios de aceite marcada, com evidência (comando + saída resumida);
    (d) o texto pronto da sua entrada na §R5;
    (e) riscos e pendências.
```

---

### Onda 0 — Ignição (D1–D3) · sem dependências, tudo em paralelo

#### T0.1 · Verificação de premissas
**Agente:** pesquisador · **Depende de:** — · **Esforço:** M
**Entregáveis:** seção §R1 preenchida (entre os marcadores dela) e uma proposta de ajuste do bloco canônico `providers.yaml` (§3.6), registrada em §R3

**Critérios de aceite**
- [ ] §R1 tem uma tabela com ≥ 40 premissas: repositórios, licenças, versões, IDs de modelo, preços, deprecações, regiões e parâmetros de API.
  - Cada linha traz status ✅ confirmado / ⚠️ diferente / ❌ não encontrado, o valor real, a URL da fonte primária e a data de acesso.
- [ ] Confirmados, para `artcc/freelingo`, `wzsyyh/SpeaKoach` e `pretzelai/openlingo`: existência, licença, stack, atividade recente e forma de execução.
- [ ] Confirmados os IDs vigentes no OpenRouter e na OpenAI para **todos** os perfis da §3.6, com alternativa para cada ❌.
  - Inclui comparar claude-sonnet-4.6 com claude-sonnet-5.5 (latência e preço) para `voice_nuance`.
- [ ] Confirmados os parâmetros:
  - AssemblyAI: `disfluencies`, `format_text`;
  - OpenAI Realtime: `semantic_vad`, `conversation: "none"`, suporte no Pipecat/LiveKit;
  - Azure PA: `EnableProsodyAssessment`, `NBestPhonemes`, prosódia só en-US e só via SDK;
  - OpenRouter: `session_id`, `preferred_max_latency`, `require_parameters`;
  - Speechace: `score/speech`, `cefr_score`;
  - py-fsrs: `Scheduler`, `Optimizer`.
- [ ] Confirmadas as datas de desligamento dos modelos de áudio legados da OpenAI e as regiões de *Agent Worker* do LiveKit Cloud.
- [ ] §R1 fecha com três subseções:
  1. **"Impacto no roadmap"**: tarefas afetadas e ajuste proposto;
  2. **"Config sugerida"**: bloco YAML com os IDs que existem hoje;
  3. **"Decisão sobre a base"**: confirma o FreeLingo ou recomenda a rota MIT, com justificativa.

**Prompt**
```text
Papel: pesquisador. Objetivo: validar TODAS as premissas factuais do ROADMAP.md antes de qualquer código. A Parte III
(K1, K2) reproduz dois relatórios gerados por pesquisa automatizada em nov–dez/2026. Eles podem conter versões
inventadas, preços desatualizados ou parâmetros errados.
Para cada item das §2 e §3.6 (app base, doadores, stack, perfis de provedor, preços, deprecações, regiões) e para os
parâmetros de API listados nos critérios desta tarefa, consulte a FONTE PRIMÁRIA: repositório no GitHub (README,
LICENSE, último commit, docker-compose), documentação oficial e página de preços.
Escreva SÓ dentro dos marcadores de §R1. Formato: premissa | status (✅/⚠️/❌) | valor real | URL | data.
Não invente nada: o que não achar é ❌. Benchmarks de terceiros, marque como "não verificável" com a origem.
Feche com: (1) "Impacto no roadmap" (IDs de tarefa + ajuste); (2) "Config sugerida" (YAML com os IDs que existem
HOJE para cada perfil da §3.6); (3) "Decisão sobre a base" (artcc/freelingo ou pretzelai/openlingo, com justificativa).
Proponha em §R3 (status "proposto") as mudanças do bloco canônico providers.yaml. Não altere código nem blocos canônicos.
```

#### T0.2 · Fork + subir FreeLingo + mapa do código
**Agente:** infra · **Depende de:** — · **Esforço:** M
**Entregáveis:** repositório git inicializado; FreeLingo rodando; §R2 (mapa do código real) e §R6 (comandos de desenvolvimento) preenchidas

**Critérios de aceite**
- [ ] `english-project/` é um repositório git com `upstream = artcc/freelingo`. O `main` contém o código do FreeLingo e o `ROADMAP.md` na raiz. Não há nenhum outro `.md` nosso.
- [ ] `docker compose up -d` sobe frontend, backend, Postgres e Redis sem erros e com *healthchecks* OK (Windows: Docker Desktop + WSL2 documentados em §R6).
- [ ] O microfone funciona: `localhost` em dev; HTTPS via Caddy ou Tailscale Serve para o celular. `/ws/*` é encaminhado **direto** ao `backend:8000`, com *upgrade* de WebSocket comprovado.
- [ ] `vm.overcommit_memory=1` aplicado para o Redis, ou o equivalente no WSL2 registrado em §R6.
- [ ] Nivelamento CEFR concluído e 1 conversa persistida no Postgres (consulta SQL de prova em §R6).
- [ ] `grep` comprovando **zero** referências a modelos da lista `forbidden_models` (§3.6), ou a lista de substituições feitas.
- [ ] §R2 descreve:
  - os diretórios reais e o mapeamento para a §3.2;
  - todos os pontos de chamada de IA;
  - o fluxo do `/ws/conversation`;
  - onde vivem o SM-2 e os flashcards;
  - modelos de dados, tabela de usuários e **tipo da PK** (para `user_id` na §3.5);
  - migrações (Alembic), filas/workers e autenticação;
  - testes existentes e como rodá-los;
  - os **pontos de costura** para as Ondas 2–4 (`arquivo:linha`);
  - a **lista de `.md` do upstream** (a *allowlist* do `roadmap_sync`);
  - a seção **"Divergências"** em relação à §3.

**Prompt**
```text
Papel: infra.
1) Transforme C:\Users\kluse\Projects\english-project num repositório git privado: git init; git remote add upstream
   https://github.com/artcc/freelingo; git fetch upstream; merge da branch padrão com --allow-unrelated-histories.
   O ROADMAP.md fica na raiz e é o único markdown nosso. Os markdowns do upstream ficam intocados.
2) Crie o .env a partir do exemplo do projeto e mantenha o .env.example alinhado à §3.9 (sem valores). Garanta que o
   .env está no .gitignore e suba com docker compose.
3) Microfone: em dev, use http://localhost. Para o celular, configure Caddy com HTTPS (ou Tailscale Serve) em
   infra/caddy/ e encaminhe /ws/* direto ao backend:8000 (rewrites do Next.js não fazem upgrade de WebSocket).
4) Aplique vm.overcommit_memory=1 para o Redis. No Windows/WSL2, registre como na §R6.
5) Confirme que o áudio do FreeLingo usa Realtime TTS / gpt-transcribe e nenhum modelo de forbidden_models.
6) Leia o código e preencha a §R2 (entre os marcadores) com os itens dos critérios, citando arquivo:linha.
7) Preencha a §R6 com: subir, parar, logs, testes, resetar banco, consulta SQL de prova.
NÃO altere a lógica do app. Se o repositório divergir da §2/§3 (stack, licença, nomes de pastas, tipo de user_id),
registre em §R2 "Divergências" e proponha a correção em §R3.
```

#### T0.3 · Sandbox SpeaKoach + avaliação
**Agente:** infra (+ 👤 você testa) · **Depende de:** — · **Esforço:** P
**Entregáveis:** `sandbox/speakoach/` (no `.gitignore`); §R4.2 preenchida

**Critérios de aceite**
- [ ] SpeaKoach rodando via Docker, com a chave do OpenRouter configurada **pela tela Settings** (nunca em arquivo versionado).
- [ ] Você executou as 3 sessões de 5 min do roteiro abaixo (👤):
  1. leitura guiada com pares mínimos /i–ɪ/ (*ship/sheep, bit/beat, live/leave, fill/feel*) e codas finais (*worked, stopped, about*);
  2. 1 min de fala livre sobre o seu trabalho;
  3. a mesma ideia reescrita em *casual / native / formal*.
- [ ] §R4.2 registra:
  - os componentes candidatos a transplante (arquivos e módulos: Estúdio de Takes, alinhador CTC/GOP, comparador de IPA, gerador de 3 registros);
  - os acoplamentos de cada um e a licença;
  - o tempo de reavaliação de *take*;
  - os falsos positivos que você percebeu;
  - as limitações.

**Prompt**
```text
Papel: infra. Clone wzsyyh/SpeaKoach em sandbox/speakoach (adicione sandbox/ ao .gitignore) e suba com docker compose.
Oriente o usuário a colar a chave do OpenRouter na tela Settings; não grave chaves em disco versionado.
Apresente ao usuário, no chat, o roteiro de 3 sessões da T0.3 (ROADMAP §7) e PEÇA que ele execute; aguarde.
Depois, preencha a §R4.2 do ROADMAP (entre os marcadores): módulos/arquivos a transplantar para o FreeLingo (Estúdio de
Takes, CTC/GOP, comparador de IPA esperado vs. ouvido, 3 registros), dependências de cada um, licença (MIT), tempo
medido de reavaliação de take, qualidade percebida pelo usuário e riscos. Não copie código para o repo principal.
```

#### T0.4 · Conteúdo pedagógico base
**Agente:** pedagogo · **Depende de:** — · **Esforço:** G
**Entregáveis:**
- `content/taxonomy/pb_en.yaml`
- `content/protocols/{four_three_two,shadowing,daily_plan}.yaml`
- `content/drills/minimal_pairs_pb.yaml`
- `content/scenarios/pragmatics.yaml`
- `content/personas.yaml`
- `content/schemas/content_*.json`
- `scripts/lint_content.py`

A rubrica e as chaves da taxonomia **não** são criadas aqui: elas são blocos canônicos da §3.6.

**Critérios de aceite**
- [ ] `pb_en.yaml` cobre **exatamente** as 8 chaves do bloco canônico `taxonomy/keys.yaml` (o `lint` compara). Cada chave traz:
  - o mecanismo PB→EN;
  - ≥ 5 exemplos errado → certo;
  - como detectar (texto vs. só acústica);
  - uma dica curta em português.
- [ ] Protocolos:
  - **4/3/2 modificado:** tempos, intercalação de tópicos, 3–5 *chunks* prévios, máximo de 2–3 correções entre a 1ª e a 2ª rodada, autoavaliação por rubrica, modo 3/2/1;
  - **shadowing:** trechos de 60–90 s, 5–8 repetições, 10–15 min por sessão, gravação da última tentativa;
  - **plano diário:** 60 min nos Quatro Pilares (§4.4).
- [ ] ≥ 40 pares mínimos cobrindo /i–ɪ/, /ɛ–æ/, /u–ʊ/, codas finais (epêntese) e /t, d/ + /i/ (palatalização).
- [ ] ≥ 20 cenários de pragmática corporativa: recusar prazo, discordar com educação, negociar escopo, dar feedback negativo, *hedging* calibrado, tomar e segurar o turno. Cada um traz o ato de fala-alvo, *chunks* úteis e um critério de sucesso observável.
- [ ] ≥ 6 personas de fricção: diretor cético, cliente ocupado, entrevistador técnico, colega impaciente, stakeholder confuso e avaliador Toastmasters.
- [ ] Cada decisão de protocolo cita a seção da Parte III que a sustenta (campo `source`, ex.: `"K1 §1 Shadowing"`).
- [ ] `python scripts/lint_content.py` passa.

**Prompt**
```text
Papel: pedagogo (SLA, fonologia contrastiva PB→EN, ensino de pragmática para adultos B2).
Fonte de verdade: ROADMAP.md, Parte III:
- K1 §1: técnicas e evidências;
- K1 §2: tabela de interferência PB→EN;
- K1 §6: protocolo diário, prompts e transição por nível;
- K2 §3: rubrica, cards e reinjeção.
Use também §4.2–§4.4 da Parte I.
Crie os arquivos de conteúdo dos Entregáveis, cada YAML com o JSON Schema correspondente em content/schemas/, mais o
script scripts/lint_content.py. O script valida todos os YAML e confere que pb_en.yaml usa exatamente as chaves de
content/taxonomy/keys.yaml (gerado do bloco canônico da §3.6).
Perfil do aluno: brasileiro, B2, usa inglês no trabalho (reuniões, negociação, entrevistas técnicas, apresentações).
Priorize cenários profissionais. Exemplos em inglês americano natural; explicações ao aluno em português, curtas.
Não invente evidência: cada decisão cita a seção de K1/K2 no campo "source".
Se achar que a rubrica ou as chaves canônicas precisam mudar, proponha em §R3 (status "proposto") em vez de editar os
blocos.
```

#### Também na Onda 0 (👤): **H1 · Baseline + metas** e **H2 · Protocolo diário com ferramentas prontas**. Veja a [§8](#8-trilha-humana-você).

---

### Onda 1 — Contratos em código (S1)

#### T1.1 · Contratos em código + CI de fonte única
**Agente:** arquiteto · **Depende de:** T0.1, T0.2, T0.4 · **Esforço:** M
**Entregáveis:**
- `scripts/roadmap_sync.py` e os arquivos gerados dos blocos canônicos (§3.5–§3.7 e Apêndice A)
- `packages/contracts/`: JSON Schemas, modelos Pydantic gerados, tipos TS gerados, `events.yaml`, SQL
- `content/schemas/{acoustic_evidence,session_insights,spoken_card,activity,review_result}.json`
- `backend/app/ext/events/`: barramento Redis Streams com idempotência e DLQ
- Esqueletos: `backend/app/ext/api/`, `services/voice-engine/`, `packages/llm_router/`
- `docker-compose.override.yml` (esqueleto)
- `.github/workflows/ci.yml`
- `THIRD_PARTY_NOTICES.txt`
- ADRs de §R3 revisados

**Critérios de aceite**
- [ ] `roadmap_sync.py --write` gera todos os arquivos canônicos, e `--check` passa. O `--check` também falha se:
  - houver marcadores `BEGIN/END` desbalanceados;
  - existir algum `.md` versionado fora de `ROADMAP.md` e da *allowlist* do upstream (§R2).
- [ ] Os blocos canônicos foram ajustados ao que a §R1 e a §R2 revelaram (tipo de `user_id`, IDs de modelo), com a entrada correspondente em §R3.
- [ ] Os JSON Schemas (draft 2020-12) seguem a §4.1 e têm ≥ 1 exemplo válido cada; `validate_schemas.py` passa. Modelos Pydantic e tipos TS são gerados por script e não são editados à mão.
- [ ] O barramento de eventos implementa `events.yaml`: `publish`, `consume` com consumer group, chave de idempotência, 3 tentativas com *backoff* e DLQ, tudo com testes.
- [ ] A CI (`ci.yml`) roda lint, tipos, unidade, contrato, `roadmap_sync --check`, `validate_schemas`, `lint_content` e `gitleaks`.
- [ ] Os esqueletos compilam e sobem (`docker compose up` com os serviços novos em modo *no-op*). Cada arquivo-esqueleto traz um `TODO(T<id>)`.
- [ ] ADR-001 a ADR-010 da §R3 passam para "aceito" ou "revisado", com justificativa.

**Prompt**
```text
Papel: arquiteto. Transforme a §3 do ROADMAP em contratos executáveis, para que as Ondas 2–9 trabalhem em paralelo
sem conflito.
1) Escreva scripts/roadmap_sync.py conforme a §3.8:
   - extrai cada bloco cuja linha anterior é exatamente o marcador canonical (linha inteira, coluna 0);
   - --write gera os arquivos; --check compara;
   - valida os marcadores BEGIN/END;
   - bloqueia .md fora da allowlist registrada em §R2.
2) Ajuste os blocos canônicos ao que §R1 e §R2 revelaram (tipo de user_id, IDs de modelo), registrando em §R3.
   Depois rode --write.
3) Escreva os JSON Schemas conforme a §4.1 e gere os modelos Pydantic e os tipos TS com os geradores da §3.9.
4) Implemente o barramento de eventos (events.yaml) em backend/app/ext/events/, reaproveitando o mecanismo de fila do
   upstream se a §R2 indicar um equivalente (registre a escolha no ADR-004).
5) Crie os esqueletos da §3.2 (com TODO(T<id>)), o docker-compose.override.yml (minio, workers, voice-engine no-op),
   a CI da §3.9 e o THIRD_PARTY_NOTICES.txt.
6) Revise os ADRs da §R3 e marque cada um como aceito ou revisado.
Não implemente features.
```

#### T1.2 · Golden set de avaliação
**Agente:** qa · **Depende de:** H1, T0.4 · **Esforço:** M
**Entregáveis:** `eval/golden/manifest.yaml`; stubs `eval/eval_{verbatim,synthesizer,capt,latency}.py`; §R4.3 preenchida (roteiro de gravação, métricas e como rodar)

**Critérios de aceite**
- [ ] ≥ 30 amostras, assim divididas:
  - as suas gravações de baseline (H1);
  - ≥ 15 gravações suas com **erros deliberados**: vogal trocada (*ship* → *sheep*), epêntese, palatalização, "is important to" sem *it*, objeto omitido, preposição errada, recusa evasiva;
  - ≥ 5 controles com voz nativa (TTS).
- [ ] Cada amostra traz o texto pretendido, a transcrição literal esperada (com *um/uh*) e os erros anotados com a taxonomia (§4.2).
- [ ] O roteiro de gravação (frases com erro deliberado + versão correta) está **dentro da §R4.3**, para você gravar lendo o próprio ROADMAP.
- [ ] Métricas definidas com fórmula na §R4.3:
  - preservação de erros no verbatim;
  - recall e precisão do sintetizador por taxonomia;
  - F1 de *fillers*;
  - precisão dos achados fonéticos;
  - latência p50/p95.
- [ ] Os áudios ficam fora do git (MinIO ou git-lfs); só o manifesto é versionado.
- [ ] `python eval/eval_verbatim.py --dry-run` roda sobre o manifesto.

**Prompt**
```text
Papel: qa. Monte o conjunto de avaliação que vai provar se o sistema enxerga os erros REAIS deste aluno.
1) Escreva na §R4.3 do ROADMAP (entre os marcadores) o roteiro de gravação: frases com erros deliberados de cada chave
   da taxonomia (content/taxonomy/pb_en.yaml) + a versão correta de cada uma. Peça as gravações ao usuário e aguarde.
2) Gere ≥ 5 controles nativos com TTS (vozes variadas).
3) Anote cada amostra no eval/golden/manifest.yaml (texto pretendido, verbatim esperado, erros com taxonomia).
4) Escreva stubs executáveis dos avaliadores (verbatim, sintetizador, CAPT, latência), com as fórmulas e o modo
   --dry-run. Eles serão completados nas T3.5, T4.2, T5.1 e T6.3.
5) Documente na §R4.3 as métricas e como rodar.
Áudios fora do git. Nenhum arquivo .md.
```

---

### Onda 2 — Fundações paralelas (S1–S2)

#### T2.1 · Roteador Dual-Key (`llm_router`)
**Agente:** backend · **Depende de:** T1.1 · **Esforço:** M
**Entregáveis:** pacote `packages/llm_router` (usado pelo backend e pelo voice-engine); adaptador no FreeLingo; seletor de motor na tela de sessão

**Critérios de aceite**
- [ ] Interface única `complete()`, `stream()` e `structured(schema)` sobre OpenRouter (`https://openrouter.ai/api/v1`) e OpenAI direta (Responses API + emissão de token efêmero para Realtime).
- [ ] Perfis lidos de `providers.yaml`. Envia `session_id` *sticky* e `provider.preferred_max_latency: {"p90": 1.2}` e **não** fixa `provider.order`.
- [ ] `structured()` usa `response_format: json_schema` + `provider.require_parameters: true`, valida a resposta localmente e faz 1 retry com o erro de validação.
- [ ] Alterna OpenRouter ↔ OpenAI pela UI sem reiniciar serviços.
- [ ] **Cache hit ≥ 75%** numa sessão de 15+ turnos (medido pelo *usage* do OpenRouter), com teste reproduzível documentado.
- [ ] Emite um registro de uso (tokens, custo, TTFT, provedor) para a telemetria (T2.3).
- [ ] Testes unitários com mocks, mais um teste de integração opcional marcado `@pytest.mark.live` (exige chave).

**Prompt**
```text
Papel: backend. Implemente packages/llm_router, uma biblioteca Python instalável no backend do FreeLingo e no
services/voice-engine. Use os perfis de config/providers.yaml (voice_fast, voice_nuance, diagnostic_frontier,
realtime) e as regras do K2 §2.2:
- session_id constante por sessão (KV cache sticky);
- preferred_max_latency {"p90": 1.2}; nunca provider.order fixo;
- structured(): json_schema + require_parameters:true;
- o prefixo do prompt deve ser byte-idêntico entre turnos.
Preserve a integração direta com a OpenAI que o FreeLingo já tem (veja §R2) e exponha um seletor de motor
por sessão. Toda chamada emite um evento de uso (provider_usage) com tokens, custo estimado e TTFT.
Escreva testes com mocks e um teste live opcional que meça o cache hit numa sessão de 15 turnos.
```

#### T2.2 · Migrações DB + pgvector
**Agente:** backend · **Depende de:** T1.1 · **Esforço:** M
**Entregáveis:** imagem Postgres 16 com pgvector; migrações Alembic das 16 tabelas do schema `ep`; repositórios/DAOs; testes

**Critérios de aceite**
- [ ] pgvector disponível no compose e extensão criada via migração.
- [ ] As 16 tabelas do schema `ep` (§3.5) existem, com FKs e índices. Um teste compara `pg_dump -s -n ep` com o bloco canônico.
- [ ] Índices de busca: HNSW em `error_nodes.embedding`, FTS (`tsvector`) em `pattern_key` + descrição, e `hnsw.iterative_scan = relaxed_order` nas consultas filtradas por usuário.
- [ ] `spoken_review_logs`, `word_review_logs` e `word_game_answers` são *append-only* (trigger bloqueia UPDATE/DELETE), e todos os timestamps são UTC.
- [ ] A busca híbrida `find_similar_error_nodes(user_id, text, k=10)` tem teste: retorna top-k filtrado por usuário e taxonomia.
- [ ] `upgrade`/`downgrade` testados num banco descartável.

**Prompt**
```text
Papel: backend. Implemente no banco do FreeLingo as 16 tabelas do schema ep (bloco canônico da §3.5), com migrações Alembic
no padrão do projeto (veja §R2). Inclua um teste que compara pg_dump -s -n ep com o bloco canônico. Troque a imagem do Postgres por uma com pgvector (mesma major 16) sem perder dados.
Crie os índices HNSW + FTS, a busca híbrida (combinação ponderada de similaridade vetorial e ts_rank, pesos em config)
e o trigger append-only nos review logs. Exponha repositórios/DAOs tipados para as próximas tarefas.
Teste upgrade/downgrade e a busca híbrida com dados sintéticos.
```

#### T2.3 · Telemetria de latência e custo
**Agente:** backend · **Depende de:** T1.1 · **Esforço:** M
**Entregáveis:** módulo `telemetry`; tabela `provider_usage` populada; `GET /admin/usage`; CLI `scripts/usage_report.py`

**Critérios de aceite**
- [ ] API única `record_usage(provider, model, unit, qty, cost_usd, latency_ms, session_id, meta)`, usada por LLM, STT, TTS e CAPT.
- [ ] *Spans* por turno de voz (STT/EOT, TTFT do LLM, TTFB do TTS, rede) com p50/p95 por modo (A/B).
- [ ] Teto mensal de `flags.yaml`: alerta em 80%; em 100%, provedores pagos **opcionais** são bloqueados (o perfil `lite` continua funcionando).
- [ ] O relatório mostra custo por dia, por provedor, e **R$ por hora de fala ativa** (câmbio configurável).

**Prompt**
```text
Papel: backend. Crie o módulo de telemetria descrito na §3 do ROADMAP (tabela ep.provider_usage): registro de uso e custo por chamada,
spans de latência por turno de voz e agregações p50/p95. Implemente o teto mensal de config/flags.yaml (alerta em 80%,
bloqueio dos opcionais em 100%) e um relatório (endpoint admin + CLI) com custo por dia/provedor e R$/hora de fala
ativa. Nada de dados de áudio ou transcrição na telemetria: só métricas. Teste agregações e o bloqueio por teto.
```

#### T2.4 · Prompts do tutor + suíte de evals
**Agente:** pedagogo + qa · **Depende de:** T1.1, T1.2 · **Esforço:** M
**Entregáveis:**
- Apêndice A.1 (prefixo estático, EN) → `content/prompts/tutor_core.txt`
- Apêndice A.2 (template da cauda) → `content/prompts/tutor_tail.txt`
- Relatório de fim de sessão (bloco ENDING do A.1)
- Apêndice A.1b (variante Realtime) → `content/prompts/realtime_variant.txt`
- `eval/prompt_evals/` (≥ 40 casos) + `eval/eval_prompts.py`

**Critérios de aceite**
- [ ] Os prompts partem do Apêndice A.1/A.2 e incorporam personas e cenários da T0.4.
- [ ] ≥ 40 casos (turnos do aluno com erros PB típicos), com asserções:
  - não elogia o inglês;
  - **não** dá a resposta na 1ª tentativa;
  - aponta ≤ 1 erro crítico;
  - pede autorreparo com uma pista curta;
  - mantém a persona;
  - ≤ 3 frases por turno;
  - nunca comenta pronúncia sem `[ACOUSTIC_EVIDENCE]`.
- [ ] As asserções combinam checagens determinísticas (contagem de frases, palavras proibidas) com um LLM-juiz via `structured()`.
- [ ] **Taxa de aprovação ≥ 90%** nos perfis `voice_fast` e `voice_nuance`. JSON salvo em `eval/reports/` e resumo na §R4.5.
- [ ] O hash SHA-256 do prefixo renderizado é estável entre sessões (teste).

**Prompt**
```text
Papel: pedagogo + qa. Escreva os prompts de runtime do tutor (inglês) partindo do Apêndice A.1/A.2 do ROADMAP, com as
personas e cenários de content/. Separe um PREFIXO estático (regras, política de correção, personas) de uma CAUDA
dinâmica (contexto da sessão, alvos escondidos, evidência acústica): o prefixo precisa ser byte-idêntico entre sessões.
Itere a variante para Realtime no bloco A.1b (instruções mais curtas, mesmas regras).
Construa a suíte eval/prompt_evals com ≥40 casos baseados nos erros da taxonomia e no golden set (T1.2), com checagens
determinísticas + LLM-juiz. Rode contra voice_fast e voice_nuance, itere nos prompts até ≥90% de aprovação e salve o
relatório. Registre na §R4.5 cada mudança de prompt com a taxa de aprovação resultante. Os prompts vivem nos blocos canônicos
do Apêndice A: edite-os lá e rode roadmap_sync --write.
```

---

### Onda 3 — Primeiro ciclo ponta a ponta (S2–S3)

#### T3.1 · Tutor anti-bajulação integrado + ferramentas agênticas
**Agente:** backend · **Depende de:** T2.1, T2.4 · **Esforço:** M
**Entregáveis:** tutor do FreeLingo usando `content/prompts` via `llm_router`; ferramentas tipadas; seletor de persona e cenário; evento `session.ended`

**Critérios de aceite**
- [ ] O tutor (*Capi*) monta o contexto como prefixo + cauda (T1.1) e usa os perfis do router.
- [ ] As ferramentas `readMemory`, `addMemory`, `rewriteAllMemory`, `createUnit` e `readArticle` foram adaptadas do OpenLingo (MIT, com atribuição) e são tipadas e testadas.
- [ ] A UI de sessão permite escolher persona, cenário (`content/scenarios`) e motor.
- [ ] Ao encerrar (ou ao dizer "END SESSION"), o tutor gera o relatório e emite `session.ended` com o transcript por *utterance* e metadados.
- [ ] A suíte de evals da T2.4 roda no CI contra o tutor **integrado** e passa com ≥ 90%.

**Prompt**
```text
Papel: backend. Integre os prompts de content/prompts ao tutor do FreeLingo (pontos de integração em §R2),
usando o llm_router com o layout prefixo + cauda. Adapte do pretzelai/openlingo (MIT; registre em
THIRD_PARTY_NOTICES.txt) as ferramentas readMemory/addMemory/rewriteAllMemory/createUnit/readArticle, como tool calls
tipadas no backend Python. readArticle deve aceitar uma URL de artigo da área profissional do usuário.
Adicione na UI a escolha de persona, cenário e motor. Ao fim da sessão, emita session.ended conforme o contrato.
Coloque a suíte eval/prompt_evals no CI contra o tutor integrado.
```

#### T3.2 · Motor FSRS-6 (substitui SM-2)
**Agente:** backend · **Depende de:** T2.2 · **Esforço:** M
**Entregáveis:** serviço `srs` com py-fsrs; API de revisão; migração SM-2 → FSRS

**Critérios de aceite**
- [ ] Configuração `Scheduler(desired_retention=0.90, learning_steps=(1m, 10m), relearning_steps=(10m,), enable_fuzzing=True)`, com parâmetros vindos de config.
- [ ] O estado fica serializado em `spoken_cards.fsrs_state_json`, e `due_at` é indexado.
- [ ] Endpoints:
  - `GET /reviews/due?limit=` — cards vencidos;
  - `POST /reviews/{card_id}` — recebe `rating` 1–4, `mode` ∈ {`active_drill`, `shadowing_take`, `spontaneous_live`, `anki_mobile`} e métricas; grava o log *append-only* e reagenda.
- [ ] Os cards SM-2 existentes do FreeLingo migram para FSRS sem perder o histórico, ou o SM-2 é desativado (decisão documentada).
- [ ] Testes: sequências de ratings geram intervalos coerentes; tudo em UTC; *fuzz* com *seed* determinística nos testes.
- [ ] Limite diário de cards novos configurável.

**Prompt**
```text
Papel: backend. Substitua o SM-2 do FreeLingo (localização em §R2) por py-fsrs (FSRS-6), conforme o
K2 §3.2 e o ADR-005 (o app é a fonte da verdade). Implemente o serviço srs, a API de revisão e a migração
dos cards antigos. Os logs são append-only, em UTC, no formato exigido pelo fsrs-optimizer (T8.1).
Aceite o mode spontaneous_live (usado pela reinjeção) e anki_mobile (ponte da T7.3).
Cubra com testes de propriedade (intervalos não decrescem em sequências Good/Easy) e testes de borda.
```

#### T3.3 · Voice-engine Modo A (LiveKit + Pipecat, cascata)
**Agente:** voz · **Depende de:** T2.1, T2.3 · **Esforço:** G
**Entregáveis:** `services/voice-engine` (Python, Pipecat + LiveKitTransport) como *Agent Worker* em us-east; emissão de token de sala no backend; cliente no Next.js

**Critérios de aceite**
- [ ] Pipeline: `LiveKitInput → VAD local → Smart Turn v3.2 / Deepgram Flux → llm_router (voice_fast | voice_nuance) → Cartesia Sonic 3.6 → LiveKitOutput`.
- [ ] O worker roda em **us-east** (LiveKit Cloud Agents ou VPS em Ashburn). O cliente entra pela borda de SP.
- [ ] **VAD local** impede o envio de silêncio ao Deepgram (cobrança por silêncio).
- [ ] ***Barge-in*:** ao interromper, o cliente descarta o buffer de TTS imediatamente (o Cartesia pode mandar ~764 ms residuais).
- [ ] Pausas de hesitação de até 2 s **não** encerram o turno em 10/10 testes roteirizados.
- [ ] **p50 < 800 ms** com `voice_fast`, medido de SP pela telemetria (T2.3). p50/p95 registrados na §R4.1.
- [ ] Transcrição e respostas de cada turno persistidas e ligadas à sessão do FreeLingo (`session.ended` emitido).

**Prompt**
```text
Papel: voz. Crie services/voice-engine em Python com Pipecat usando LiveKitTransport, implantado como Agent Worker em
us-east (o LiveKit Cloud não tem worker gerenciado em SP; a borda de SP + worker em Ashburn é a topologia de menor
latência, segundo o K2 §2.1).
Modo A: VAD local → Smart Turn v3.2 / Deepgram Flux → llm_router (prompts de content/prompts) → Cartesia Sonic 3.6.
O backend do FreeLingo emite o token da sala; o frontend conecta com o SDK do LiveKit.
Trate barge-in descartando o buffer local de TTS. Instrumente cada etapa com a telemetria (T2.3) e registre p50/p95
medidos a partir de São Paulo na §R4.1 do ROADMAP. Persista os turnos e emita session.ended conforme o contrato.
Não use o transcript do Deepgram como evidência de erro (isso é a Trilha 2, T4.2).
```

#### T3.4 · TTS de referência + cache de áudio
**Agente:** voz · **Depende de:** T2.2 · **Esforço:** P
**Entregáveis:** serviço `tts_reference`; cache no MinIO

**Critérios de aceite**
- [ ] Gera áudio para `target_sentence` e os 3 registros de cada card, em **0,75x, 1,0x e 1,15x** (Cartesia), e em ≥ 4 vozes/sotaques (ElevenLabs) para HVPT.
- [ ] Cache por `hash(texto, voz, velocidade, modelo)` no MinIO, com URLs assinadas.
- [ ] Saída em MP3 (Anki/iOS) e WAV (comparação).
- [ ] Custo registrado em `provider_usage`.
- [ ] Testes: o cache evita regerar; há fallback para o provedor secundário em caso de erro.

**Prompt**
```text
Papel: voz. Implemente o serviço tts_reference conforme providers.yaml (tts_reference = Cartesia com controle de
velocidade; tts_hvpt = ElevenLabs multivoz). Gere e guarde no MinIO os áudios dos cards (alvo + 3 registros) nas 3
velocidades e, para HVPT, em ≥4 vozes com sotaques diferentes. Use cache por hash, URLs assinadas, MP3 + WAV,
telemetria de custo e fallback entre provedores. Exponha uma função usada pelo sintetizador (T3.5) e pelos drills (T6.4).
```

#### T3.5 · Sintetizador de insights v1 (texto) → grafo de erros, cards e atividades
**Agente:** backend + pedagogo · **Depende de:** T2.1, T2.2, T1.2 · **Esforço:** G
**Entregáveis:** worker `insights` (consome `session.ended`); prompt canônico no Apêndice A.3 (→ `content/prompts/synthesizer.txt`); pós-processamento; `eval/eval_synthesizer.py` completo

**Critérios de aceite**
- [ ] Monta a evidência (transcript por *utterance* + top-10 `error_nodes` similares + perfil do aluno) e chama `structured()` com o schema `session_insights` (perfil `diagnostic_frontier`), partindo do prompt do Apêndice A.3.
- [ ] Pós-processamento idempotente:
  - *upsert* de `error_nodes`: deduplica por similaridade ≥ limiar da config dentro da mesma taxonomia, atualiza `recurrence_count` e `ewma_mastery`;
  - cria `spoken_cards` (estado FSRS novo + áudio via T3.4) e `activities`;
  - salva `session_insights`;
  - emite `insights.ready` e `card.created`.
- [ ] O validador rejeita citações para `utterance_id` inexistente e achados sem evidência.
- [ ] Na v1, `pronunciation_findings` é **sempre vazio** (não há evidência acústica). Há um teste que garante isso.
- [ ] No golden set (T1.2): **recall ≥ 70%** e **precisão ≥ 80%** nos erros sintáticos e lexicais anotados.
- [ ] Reprocessar a mesma sessão não duplica nós, cards nem atividades.
- [ ] Preenche `suggested_words` (≤ 5, com evidência). Na v1 entram só sinais lexicais: palavra dita em português no meio da frase, pedido de ajuda ("how do you say…") ou palavra trocada.

**Prompt**
```text
Papel: backend + pedagogo. Construa o sintetizador de insights: é o coração do produto (ROADMAP §4). Ele consome
session.ended, monta a evidência (transcript por utterance_id, top-10 error_nodes via busca híbrida, perfil do aluno,
taxonomia de content/taxonomy) e chama llm_router.structured() com content/schemas/session_insights.json.
Parta do prompt do Apêndice A.3 e itere-o no próprio bloco canônico (gerado em content/prompts/synthesizer.txt).
Pós-processe de forma idempotente (upsert de error_nodes com dedup, cards com estado FSRS novo e áudio via
tts_reference, atividades conforme o mapa taxonomia→atividade). Valide cada citação contra os utterances reais e
descarte o que não tiver evidência. Nesta versão NÃO há evidência acústica: pronunciation_findings deve sair vazio.
Complete eval/eval_synthesizer.py e rode no golden set; itere no prompt até recall ≥70% e precisão ≥80%.
```

#### T3.6 · Banco de palavras + enriquecimento + distratores
**Agente:** backend + pedagogo · **Depende de:** T2.1, T2.2 · **Esforço:** M
**Entregáveis:**
- Serviço `backend/app/ext/words/{bank,enrichment,distractors,lexicon}.py`
- Rotas `POST/GET/PATCH /api/ext/words`
- Workers `word_enrichment` e `word_distractors`
- Dados lexicais em `content/lexicon/` (CMUdict + lista de frequência)
- Prompts canônicos A.8 e A.9 iterados

**Critérios de aceite**
- [ ] O cadastro é idempotente: o mesmo termo normalizado não duplica.
  - O status segue `enriching → ready` (ou `error`, com motivo).
  - Termo com erro de digitação ou que não é inglês vira `needs_review`, com sugestão; nenhuma palavra é inventada.
- [ ] Enriquecimento (A.8 via `structured()`): classe gramatical, IPA (CMUdict quando houver), tradução principal + alternativas aceitas, homófonos, exemplo EN/PT e alerta de falso cognato.
- [ ] Distratores (regras determinísticas + A.9): pool de ≥ 8 candidatos por etapa, cada um com `kind` e `similarity`.
  - **Escuta:** pares mínimos PB (`content/drills/minimal_pairs_pb.yaml`), vizinhos em IPA (distância ≤ 2) e na grafia, com preferência pelo seu banco. **Zero homófonos e zero variantes de grafia.**
  - **Tradução:** mesmo campo semântico e classe, falsos cognatos e traduções dos distratores da escuta. **Nenhuma tradução aceita da palavra-alvo.**
- [ ] Validação "só uma resposta certa" em 100% dos conjuntos salvos. Teste com ≥ 50 palavras reais, incluindo armadilhas: *sea/see*, *read*, *bat/bet*, *actually*, *pretend*, *push*.
- [ ] Licenças dos dados lexicais confirmadas em §R1 e atribuídas em `THIRD_PARTY_NOTICES.txt`.
- [ ] Custo por palavra registrado na telemetria (meta: centavos).

**Prompt**
```text
Papel: backend + pedagogo. Implemente o banco de palavras da §4.5, usando as tabelas ep.words e ep.word_distractors
da §3.5:
1) CRUD em backend/app/ext/words/bank.py e rotas /api/ext/words (cadastrar, listar, editar, suspender, arquivar),
   com normalização e dedup; cada cadastro publica word.created.
2) Worker word_enrichment:
   - dados de content/lexicon/ (CMUdict para IPA e vizinhos fonéticos; lista de frequência);
   - llm_router.structured() com o prompt A.8;
   - grava o enriquecimento e publica word.enriched.
3) Worker word_distractors:
   - gera candidatos determinísticos (pares mínimos PB da T0.4, distância de edição em IPA e na grafia, palavras do
     próprio banco) + falsos cognatos e vizinhos semânticos via A.9;
   - valida "exatamente uma resposta certa": exclua homófonos na escuta e traduções aceitas na tradução;
   - salva os pools validados.
Itere A.8 e A.9 nos blocos canônicos do Apêndice A. Teste com ≥ 50 palavras reais, incluindo armadilhas (sea/see,
read, bat/bet, actually, pretend, push). Confirme as licenças dos dados lexicais e registre a atribuição.
```

---

### Onda 4 — Voz completa e UX de estudo (S4–S5)

#### T4.1 · Modo B full-duplex (gpt-realtime-2.1)
**Agente:** voz · **Depende de:** T3.3 · **Esforço:** M
**Entregáveis:** `services/voice-engine/pipelines/mode_b_realtime.py`; alternância A↔B na UI (ADR-009: o modelo Realtime roda no worker, não no navegador)

**Critérios de aceite**
- [ ] O voice-engine abre uma conexão *server-side* com o `gpt-realtime-2.1`, usando o perfil `realtime` (`semantic_vad`, `eagerness: auto`). A chave nunca chega ao navegador.
- [ ] Usa o prompt A.1b (`content/prompts/realtime_variant.txt`), com as mesmas personas e regras do Modo A.
- [ ] A transcrição do Realtime serve só para exibição; **não** é evidência.
- [ ] Respostas *out-of-band* (`conversation: "none"`) só para telemetria, sem contaminar o histórico.
- [ ] O fork da T4.2 funciona igual: cada turno do aluno gera `utterance.recorded`.
- [ ] **p50 < 500 ms** medido de SP e registrado em §R4.1.
- [ ] A alternância A↔B funciona sem recarregar a página.

**Prompt**
```text
Papel: voz. Adicione o Modo B (full-duplex) com gpt-realtime-2.1 DENTRO do voice-engine (ADR-009). O áudio continua
entrando pelo LiveKit (borda de SP → worker em us-east), e o worker abre a conexão server-side com a OpenAI. O
OpenRouter não roteia Realtime. Use semantic_vad, o prompt A.1b e respostas out-of-band só para telemetria.
Garanta paridade com o Modo A: o áudio de cada turno do aluno passa pelo mesmo fork (fork.py, da T4.2) e gera
utterance.recorded. Meça p50/p95 a partir de São Paulo e registre na §R4.1 (entre os marcadores). Se a integração
Realtime do Pipecat/LiveKit para esse modelo não existir ou divergir de §R1, registre a alternativa em §R3 antes de
implementar.
```

#### T4.2 · Bifurcação do áudio + escuta verbatim + métricas de fluência
**Agente:** voz · **Depende de:** T3.3, T2.2 · **Esforço:** G
**Entregáveis:** `ParallelPipeline` no voice-engine; worker `verbatim` (AssemblyAI-STT-3.7); métricas; `eval/eval_verbatim.py` completo

**Critérios de aceite**
- [ ] Os *frames* do usuário são duplicados. Cada turno vira WAV PCM16 16 kHz mono no MinIO, um registro em `utterances` e um `utterance.recorded`.
- [ ] O worker chama a AssemblyAI com `disfluencies: true` e `format_text: false` e grava `transcript_verbatim` + timestamps por palavra. Depois emite `utterance.verbatim_ready`.
- [ ] Métricas por turno: `wpm`, `articulation_rate`, `mean_length_run`, `filler_count`, *fillers*/100 palavras e pausas > 1 s.
- [ ] A UI mostra a transcrição **sem higienização** (*um/uh*, repetições, falsos inícios).
- [ ] No golden set: **preservação de erros ≥ 90%** e **F1 de *fillers* ≥ 0,7**, comparados com o STT do diálogo (JSON em `eval/reports/`, resumo na §R4.3).
- [ ] O p50 do diálogo não piora mais que 20 ms com a bifurcação ligada.

**Prompt**
```text
Papel: voz. Implemente a Trilha 2 (K2 §2.3): bifurque o áudio bruto do usuário com ParallelPipeline,
salve cada turno (WAV PCM16 16 kHz mono) no MinIO e publique utterance.recorded. Crie o worker verbatim com
AssemblyAI-STT-3.7 (disfluencies:true, format_text:false), grave o transcript literal com timestamps e calcule WPM,
articulation rate, mean length of run, fillers/100 palavras e pausas. A auditoria é assíncrona: não pode adicionar
latência à conversa. Mostre o verbatim cru na UI da sessão. Complete eval/eval_verbatim.py e prove no golden set que
os erros são preservados (≥90%) melhor que pelo STT do diálogo.
```

#### T4.3 · Fila de revisão oral v1
**Agente:** frontend · **Depende de:** T3.2, T3.4 · **Esforço:** M
**Entregáveis:** tela "Revisão"; endpoint de avaliação semântica (`review_result`); testes Playwright

**Critérios de aceite**
- [ ] A tela mostra **só a pista situacional** (em português). Você grava a resposta e só então vê o alvo, o áudio nativo e a diferença.
- [ ] Nota v1 sem CAPT: checagem semântica (Apêndice A.4, schema `review_result`) + latência até o início da fala, aplicando a regra de *fallback* da rubrica. O botão "ajustar nota" grava um *override*.
- [ ] Atalhos de teclado (gravar, repetir áudio, notas 1–4); funciona no celular via HTTPS.
- [ ] Respeita o limite diário de novos cards. Mostra progresso (restantes/feitos).
- [ ] Teste Playwright: revisar 5 cards ponta a ponta com áudio simulado.

**Prompt**
```text
Papel: frontend. Construa a fila de revisão oral (K2 §3.2): mostre apenas o gatilho situacional, grave a
resposta falada sem exibir a frase em inglês, envie ao backend para avaliação semântica (prompt do Apêndice A.4 via
llm_router.structured, schema review_result) e calcule a latência até o início da fala. Aplique a regra de fallback
da content/rubrics/review_rubric.yaml para sugerir a nota; o usuário pode ajustar (override registrado).
Depois revele o alvo + áudio nativo (0,75x/1,0x) + diferenças. UX rápida, atalhos de teclado, mobile-first.
Sem elogios genéricos. Escreva testes Playwright com áudio simulado.
```

#### T4.4 · Relatório da sessão + tela "Hoje" v1
**Agente:** frontend · **Depende de:** T3.5, T3.4, T3.6 · **Esforço:** M
**Entregáveis:** tela "Relatório da sessão"; tela "Hoje" v1

**Critérios de aceite**
- [ ] Depois de `insights.ready`, o relatório mostra:
  - padrões de erro com o **trecho literal citado** e o player do áudio daquele turno;
  - colocações com 3 registros;
  - nota pragmática;
  - métricas de fluência.
- [ ] Os cards criados aparecem com ações **aceitar / editar / descartar** antes de entrar no FSRS. As atividades sugeridas aparecem com o "porquê" em português.
- [ ] A tela "Hoje" mostra a fila de revisão, as atividades pendentes, o tempo por pilar da semana (barra 25/25/25/25) e a sequência de dias.
- [ ] Nenhum texto de elogio genérico. Os pontos fortes aparecem só se o sintetizador os trouxe com evidência.
- [ ] As palavras sugeridas (`suggested_words`) aparecem com o botão **"Adicionar ao banco"** (`POST /api/ext/words`, T3.6). Nada entra no banco sem o seu clique.
- [ ] Testes de componente + 1 E2E (sessão fictícia → relatório → aceitar card → card aparece na fila).

**Prompt**
```text
Papel: frontend. Construa a tela "Relatório da sessão" a partir de session_insights (contrato em
content/schemas/session_insights.json) e a tela "Hoje" v1. Cada achado deve linkar para a evidência: trecho literal +
player do áudio do turno (URL assinada do MinIO). Permita aceitar, editar ou descartar cards antes de entrarem no FSRS
(PATCH no backend). Mostre o porquê de cada atividade e o balanço semanal dos Quatro Pilares. Mostre as palavras sugeridas com "Adicionar ao banco" (POST /api/ext/words). Tom sóbrio, sem
gamificação infantil nem elogios vazios. Testes de componente + 1 E2E.
```

#### T4.5 · Reinjeção espontânea
**Agente:** backend · **Depende de:** T3.1, T3.2, T3.5, T3.6 · **Esforço:** M
**Entregáveis:** seletor de alvos; injeção em `[HIDDEN_TARGETS]`; detector de uso espontâneo

**Critérios de aceite**
- [ ] Antes de cada sessão, seleciona 3–5 cards (vencidos ou com maior lapso; prioridade pelo `error_nodes`) e os injeta **só na cauda**. O hash do prefixo não muda (teste).
- [ ] O tutor cria situações que exigem o alvo sem citá-lo (verificado nos evals da T2.4, com casos novos).
- [ ] Um detector pós-turno (transcript verbatim quando disponível; senão o do diálogo, marcado como `low_confidence`) identifica o uso correto do alvo. Ele grava uma revisão `spontaneous_live`: **4** se o uso foi fluente, **3** se houve hesitação.
- [ ] E2E: um card-alvo usado corretamente na conversa avança no agendador; um alvo não usado continua vencido.
- [ ] Opcional (flag `reinjection.include_words`): até 2 palavras do banco em "consolidando" entram como alvos escondidos. Usar a palavra corretamente na fala gera uma revisão `spontaneous_live` no FSRS `words`.

**Prompt**
```text
Papel: backend. Implemente a reinjeção espontânea (K2 §3.3): antes de cada sessão, escolha 3–5 cards
vencidos ou mais fracos e coloque-os em [HIDDEN_TARGETS] na CAUDA do prompt (nunca no prefixo: preserve o KV cache).
O tutor deve conduzir a conversa para que o aluno precise da estrutura, sem citá-la. Após cada turno, um detector
(llm_router.structured com schema próprio) verifica se o alvo foi produzido corretamente; se sim, registre review
mode=spontaneous_live (4 fluente, 3 com hesitação). Adicione casos ao eval de prompts e um teste E2E do ciclo.
```

#### T4.6 · Minigame de palavras (escuta → tradução, tempo, ranking)
**Agente:** frontend + backend · **Depende de:** T3.6, T3.4, T3.2 · **Esforço:** G
**Entregáveis:**
- `frontend/src/features/words/` (banco, jogo, ranking)
- `backend/app/ext/words/{audio,game,selection,rating,ranking}.py`
- Rotas `/api/ext/word-game/*` e `/api/ext/words/ranking`
- FSRS preset `words`

**Critérios de aceite**
- [ ] Áudio de cada palavra em ≥ 4 vozes e sotaques (serviço da T3.4, consumindo `word.enriched`).
  - A voz é sorteada a cada aparição (HVPT).
  - `espaço` repete o áudio; dá para ouvir em 0,75x.
- [ ] Etapas e embaralhamento:
  - **Etapa 1:** 4 opções escritas embaralhadas (a certa + 3 distratores validados da escuta).
  - **Etapa 2:** 4 traduções embaralhadas (a certa + 3 distratores validados).
  - A posição da resposta certa é uniforme (teste estatístico em 1.000 sorteios, com a seed registrada).
  - O **gabarito não vai para o navegador antes da resposta**.
- [ ] Fluxo da §4.5:
  - acertou → próxima palavra na hora;
  - errou → mostra a certa, toca de novo e exibe IPA + tradução + exemplo; a palavra volta na mesma partida depois de 3–5 outras.
- [ ] Tempo e modos:
  - cronômetro visível;
  - tempo de reação medido do fim do áudio (etapa 1) e do aparecimento das opções (etapa 2);
  - modos **infinito** e **contra o relógio** (60/120 s);
  - recordes pessoais: palavras por minuto, maior sequência e tempo mediano.
- [ ] A nota FSRS sai da rubrica canônica `word_game_rubric.yaml` e é gravada em `ep.word_review_logs`. O preset `words` é separado do `spoken` (ADR-011).
- [ ] Seletor:
  - ordem: erros da partida → vencidas → novas (limite diário) → prática livre ponderada por (1 − R), com 5% de checagem de dominadas;
  - nunca repete a mesma palavra a menos de 3 itens;
  - responde em < 100 ms por item.
- [ ] Tela **Ranking**: palavras ordenadas por domínio, faixas Dominada / Consolidando / Aprendendo / Nova, contadores no topo e ações de editar, suspender e arquivar.
- [ ] Botão **"opção ambígua"** em cada etapa: incrementa `reported_ambiguous` e tira o distrator do pool depois de 2 reportes.
- [ ] Controles por teclado (1–4, espaço, enter) e toque no celular.
- [ ] Testes: Playwright joga 20 palavras com áudio simulado; testes de unidade cobrem o seletor e a rubrica.
- [ ] A calibração (tempos médios, taxa de acerto por faixa, distratores reportados) está registrada em §R4.7.

**Prompt**
```text
Papel: frontend + backend. Implemente o minigame da §4.5 de ponta a ponta.
Backend (backend/app/ext/words/):
- áudio multivoz via o serviço tts da T3.4, consumindo word.enriched;
- seletor: erros → vencidas → novas → prática livre ponderada por 1 − retrievability, com checagem de 5% das
  dominadas e distância mínima de 3 itens;
- montagem da rodada: voz sorteada + 3 distratores validados por etapa, embaralhados com seed registrada; o gabarito
  fica só no servidor;
- correção e nota pela rubrica canônica word_game_rubric.yaml → FSRS preset "words" (py-fsrs, parâmetros próprios)
  → ep.word_review_logs;
- recordes e ranking.
Frontend (frontend/src/features/words/):
- cadastro e lista do banco;
- tela do jogo: etapa 1 escuta → etapa 2 tradução, feedback, cronômetro, modos infinito e contra o relógio,
  atalhos de teclado, mobile-first;
- tela Ranking com faixas.
Sem elogios genéricos: o feedback é factual (certo/errado, tempo, recorde). Registre a calibração em §R4.7.
Deixe o ponto de extensão da etapa 3 (fala) desligado por flag: ela é a T6.5.
```

---

### Onda 5 — Pronúncia objetiva e fluência guiada (S5–S6)

#### T5.1 · CAPT Azure (worker)
**Agente:** fonetica · **Depende de:** T4.2 · **Esforço:** G
**Entregáveis:** worker `capt_azure`; normalizador para `acoustic_evidence.json`; mapeador fonema→taxonomia; `eval/eval_capt.py` completo

**Critérios de aceite**
- [ ] Azure Speech **SDK** (região `brazilsouth`, com *fallback* configurável), configurado com `PronunciationAssessmentConfig`: `Granularity.Phoneme`, `PhonemeAlphabet = IPA`, `EnableProsodyAssessment()`, `EnableMiscue = True` e `NBestPhonemes`.
- [ ] Modo **roteirizado** (`ReferenceText` = frase do card) e modo **espontâneo** (`ReferenceText` = verbatim validado da T4.2).
- [ ] Gravações > 30 s são segmentadas, com comparação manual de *miscues* (o `EnableMiscue` não atua em modo contínuo).
- [ ] A saída é normalizada para `acoustic_evidence` e gravada em `utterances.azure_capt_json`. Depois emite `utterance.capt_ready`.
- [ ] Fonemas com erro são mapeados para a taxonomia PB (ex.: /ɪ/ ouvido como /i/ → `vowel_collapse`) pelas regras da T0.4.
- [ ] No golden set: detecta **≥ 70%** dos erros fonéticos deliberados. **Reavaliação de *take* < 2 s (p50).**
- [ ] O uso de horas é controlado (5 h grátis no F0 antes de ir para o tier pago, conforme o perfil).

**Prompt**
```text
Papel: fonetica. Implemente o worker de CAPT com o Azure Speech SDK (a prosódia NÃO existe na REST API e só existe para
en-US). Siga o K2 §2.4 e K2 §3.2: phoneme granularity, IPA, prosódia, miscue, NBestPhonemes; modo roteirizado
para cards e espontâneo usando o verbatim da Trilha 2 como ReferenceText. Normalize tudo em
content/schemas/acoustic_evidence.json (scores por palavra/fonema, IPA esperado vs. ouvido, ErrorType,
UnexpectedBreak/MissingBreak/Monotone). Mapeie desvios para a taxonomia PB→EN usando content/taxonomy/pb_en.yaml.
Exponha também um endpoint síncrono rápido para reavaliar takes (<2 s p50). Complete eval/eval_capt.py no golden set e registre o resultado na §R4.4.
```

#### T5.2 · Speechace v9 (flag `ultra`)
**Agente:** fonetica · **Depende de:** T4.2 · **Esforço:** M
**Entregáveis:** clientes `score/text` e `score/speech`; normalização; comparativo na §R4.4

**Critérios de aceite**
- [ ] `score/text` com `include_fluency=1` e `include_intonation=1`. `score/speech` roda no fim da sessão e em respostas > 20 s.
- [ ] A normalização segue o mesmo `acoustic_evidence`, mais campos extras: `cefr_score`, `articulation_rate`, `mean_length_run`, `all_pause_list`, `stress_score` e `pitch_range`.
- [ ] **Desligado por padrão.** Liga só no perfil `ultra`, com custo por unidade de 15 s registrado.
- [ ] A §R4.4 compara Azure × Speechace no golden set e diz se vale manter o Speechace.

**Prompt**
```text
Papel: fonetica. Integre a Speechace API v9 atrás da flag do perfil ultra (K2 §2.4, camada 2):
score/text para cards e score/speech para fala espontânea longa e fim de sessão. Normalize no mesmo schema
acoustic_evidence, com os campos extras (cefr_score, MLR, pausas, stress, pitch). Registre custo. Rode Azure e Speechace
no golden set e escreva na §R4.4 uma recomendação objetiva (manter ou desligar).
```

#### T5.3 · Modo 4/3/2 modificado em Pipecat Flows
**Agente:** voz + pedagogo · **Depende de:** T3.3, T4.2, T0.4 · **Esforço:** G
**Entregáveis:** *flow* `four_three_two`; UI com timer; métricas por rodada

**Critérios de aceite**
- [ ] Fluxo: escolher tema (do seu domínio, intercalado com temas anteriores) → estudar 3–5 *chunks* → **4 min** → feedback com **no máximo 2–3 travas** (vindas do verbatim) → **3 min** → **2 min** → autoavaliação por rubrica.
- [ ] Durante a fala, o tutor fica em silêncio, exceto pelo sinal de tempo. Há timer visível.
- [ ] Mostra as métricas de cada rodada (WPM, MLR, *fillers*/100, pausas) e a comparação 4 → 3 → 2.
- [ ] Modo 3/2/1 para dias curtos. Usa o Modo B quando a latência importar (configurável).
- [ ] Gera `activities` de acompanhamento e alimenta o sintetizador (`session.ended` com o tipo `four_three_two`).

**Prompt**
```text
Papel: voz + pedagogo. Implemente o protocolo 4/3/2 modificado (content/protocols/four_three_two.yaml) como máquina de
estados em Pipecat Flows: tema intercalado → chunks → 4 min → 2–3 travas (do verbatim, via llm_router) → 3 min → 2 min
→ autoavaliação. Durante a fala o agente só escuta (sem interromper, exceto o aviso de tempo). Mostre o timer e as
métricas por rodada vindas da Trilha 2. Ofereça 3/2/1. Ao fim, emita session.ended com o tipo four_three_two para o
sintetizador gerar cards e atividades. Teste o fluxo com áudio sintético.
```

---

### Onda 6 — Ciclo fechado com evidência acústica (S7–S8)

#### T6.1 · Estúdio de Takes
**Agente:** frontend · **Depende de:** T5.1, T3.4, T4.3 · **Esforço:** G
**Entregáveis:** componente/tela "Estúdio de Takes" (adaptado do SpeaKoach, MIT); integração com a revisão oral

**Critérios de aceite**
- [ ] A frase auditada aparece com sublinhado **âmbar (70–79)** e **vermelho (< 70)**. O *tooltip* mostra o IPA esperado vs. ouvido e a dica PB da taxonomia.
- [ ] Seletor de 3 registros, áudio-guia em 0,75x/1,0x/1,15x e botão **"Gravar novo take"**, com reavaliação pela T5.1 em < 2 s (p50).
- [ ] Histórico de *takes* com a melhor nota. Progressão automática 0,75x → 1,0x quando a nota for ≥ 80.
- [ ] Limite de **5–8 repetições por trecho**, com aviso de fadiga e sugestão de trocar de trecho.
- [ ] Abre automaticamente quando a revisão (T6.2) dá Again ou Hard.
- [ ] Atribuição MIT do SpeaKoach registrada em `THIRD_PARTY_NOTICES.txt`.

**Prompt**
```text
Papel: frontend. Transplante e adapte o Estúdio de Takes do SpeaKoach (MIT; módulos indicados na §R4.2) para o Next.js do FreeLingo, consumindo acoustic_evidence da T5.1. Use sublinhado âmbar e
vermelho, tooltip com IPA esperado vs. ouvido e dica PB, 3 registros, áudio-guia em 3 velocidades (T3.4) e regravação
com reavaliação rápida. Respeite o limite de 5–8 repetições (content/protocols/shadowing.yaml). O componente deve
abrir a partir da revisão oral quando a nota for Again/Hard. Registre a atribuição e escreva testes Playwright.
```

#### T6.2 · Rubrica CAPT→FSRS automática
**Agente:** backend · **Depende de:** T5.1, T4.3, T3.2 · **Esforço:** M
**Entregáveis:** avaliador `review_grader` que implementa `content/rubrics/review_rubric.yaml`

**Critérios de aceite**
- [ ] Combina semântica (`review_result`) + Accuracy + Prosody + latência + *fillers* e devolve uma nota 1–4 com justificativa curta em português.
- [ ] Usa a regra de *fallback* sem CAPT quando o Azure falhar (o motivo fica registrado).
- [ ] *Override* manual possível (ex.: ruído), registrado como tal.
- [ ] Os logs gravam `pron_score`, `prosody_score`, `fluency_score`, `recall_latency_ms` e `heard_ipa`.
- [ ] Testes de tabela cobrindo **todos os limiares e as bordas** (64/65, 79/80, 89/90, 1,5 s, 3,5 s, 6 s).

**Prompt**
```text
Papel: backend. Implemente o review_grader exatamente como content/rubrics/review_rubric.yaml (limiares editáveis,
nunca hardcoded). Entrada: review_result semântico + acoustic_evidence (modo roteirizado) + latência + fillers.
Saída: rating FSRS 1–4 + justificativa curta em português + gatilho para abrir o Estúdio de Takes em Again/Hard.
Grave todos os campos no spoken_review_logs. Testes de tabela para todas as bordas e para o fallback sem CAPT.
```

#### T6.3 · Sintetizador de insights v2 (multimodal)
**Agente:** backend + pedagogo · **Depende de:** T3.5, T4.2, T5.1 · **Esforço:** G
**Entregáveis:** sintetizador com evidência verbatim + acústica; `ewma_mastery` dinâmico; evals atualizados

**Critérios de aceite**
- [ ] A evidência inclui o verbatim (T4.2), o `acoustic_evidence` (T5.1 e, se ligado, T5.2), as métricas de fluência e os top-10 nós.
- [ ] `pronunciation_findings` só existe com referência a um campo acústico. O validador rejeita qualquer achado sem esse vínculo.
- [ ] Cards fonéticos trazem `target_ipa` e uma atividade ligada (`minimal_pairs` ou `shadowing`).
- [ ] `ewma_mastery` é atualizado por revisões e por uso espontâneo. Nós "dominados" (limiar da config) saem da reinjeção.
- [ ] Teste de alucinação: uma sessão nativa sem erros gera **zero** achados inventados.
- [ ] No golden set: **precisão dos achados fonéticos ≥ 80%** e **recall sintático ≥ 75%**.

**Prompt**
```text
Papel: backend + pedagogo. Evolua o sintetizador (T3.5) para usar evidência multimodal: verbatim literal + acoustic_
evidence + métricas de fluência. Princípio P3 do ROADMAP: o LLM VERBALIZA a evidência medida, nunca diagnostica
pronúncia sozinho. Todo pronunciation_finding precisa apontar para o campo acústico de origem (utterance_id + palavra +
fonema + score). Ligue cada card fonético a uma atividade minimal_pairs/shadowing. Atualize ewma_mastery a partir de
revisões e usos espontâneos. Adicione ao eval um caso de sessão sem erros (controle nativo) que deve produzir zero
achados. Itere até as metas de precisão e recall.
```

#### T6.4 · Drills: shadowing + pares mínimos (HVPT)
**Agente:** frontend + voz · **Depende de:** T5.1, T3.4, T0.4 · **Esforço:** G
**Entregáveis:** menu "Drills": `shadowing`, `minimal_pairs` (ABX + produção); CAPT local opcional

**Critérios de aceite**
- [ ] Shadowing: trecho de 60–90 s (gerado por TTS ou importado), legenda, repetição automática, **máx. 5–8 repetições**. A última tentativa é gravada e comparada (ProsodyScore + contorno).
- [ ] Pares mínimos: percepção **ABX com ≥ 4 vozes** (`tts_hvpt`), depois produção com nota Azure. Os pares vêm de `content/drills`, priorizando os nós mais fracos.
- [ ] Os resultados dos drills **não contam** no placar global de erros (ideia do *local-ai-english-tutor*, reimplementada sem copiar código).
- [ ] Modo offline opcional com CAPT local (SpeaKoach: wav2vec2 + CTC + GOP) atrás da flag `capt_local`.
- [ ] Sessões limitadas a 10–15 min, com aviso.

**Prompt**
```text
Papel: frontend + voz. Crie o menu Drills com dois exercícios:
(1) Shadowing (content/protocols/shadowing.yaml): trecho de 60–90 s, legenda, auto-repeat, teto de 5–8 repetições,
    gravação da última tentativa e comparação de prosódia via T5.1.
(2) Pares mínimos HVPT: percepção ABX com ≥4 vozes/sotaques gerados pela T3.4, depois produção avaliada pela T5.1,
    priorizando os pares dos error_nodes mais fracos.
Drills não entram no placar de erros. Opcional: modo offline com o CAPT local do SpeaKoach (MIT, com atribuição) atrás
da flag capt_local. Sessões de 10–15 min. Testes Playwright.
```

#### T6.5 · Upgrade opcional: pronúncia da palavra no minigame
**Agente:** fonetica + frontend · **Depende de:** T4.6, T5.1 · **Esforço:** M
*Opcional: não bloqueia nenhuma tarefa e fica atrás da flag `word_game.pronunciation.enabled`.*
**Entregáveis:**
- `backend/app/ext/words/pronounce.py`
- `frontend/src/features/words/game/pronounce/`
- Rota `POST /api/ext/word-game/pronounce`

**Critérios de aceite**
- [ ] A etapa 3 é opcional e vem depois da tradução: você fala a palavra, e o CAPT roteirizado (`ReferenceText` = a palavra, granularidade de fonema, IPA) devolve o IPA esperado vs. o ouvido e a dica PB da taxonomia.
- [ ] A nota é exibida como **indicativa**. `affects_rating` continua `false` até a precisão por palavra no golden set atingir `min_word_precision_to_affect` (0,80); o resultado fica em §R4.7 e a decisão em §R3 (ADR-012).
- [ ] O motor é plugável: hoje usa o perfil `capt_primary`; um modelo melhor no futuro entra só trocando config.
- [ ] Áudio e resultado são gravados em `ep.word_game_answers` (etapa `pronounce`). Erros recorrentes de pronúncia podem gerar atividades `minimal_pairs` ou `shadowing`.
- [ ] Desligar a flag remove a etapa sem afetar o resto do jogo (teste).

**Prompt**
```text
Papel: fonetica + frontend. Adicione a etapa 3 opcional do minigame (§4.5): o usuário fala a palavra e recebe a
avaliação do CAPT roteirizado (T5.1), com IPA esperado vs. ouvido.
- Fica atrás da flag word_game.pronunciation.enabled, com o motor plugável pelo perfil de config.
- A nota é só indicativa: não altere o FSRS enquanto affects_rating for false.
- Meça a precisão por palavra no golden set (amostras de palavras isoladas, com e sem erro) e registre em §R4.7.
- Proponha em §R3 ligar affects_rating só se a precisão atingir o limiar da config.
Lembre a evidência: avaliação de palavra isolada é a menos confiável (K1, gráfico K1-2).
```

---

### Onda 7 — Atividades, evolução e integrações (S9–S10)

#### T7.1 · Planejador de atividades (Quatro Pilares)
**Agente:** backend + pedagogo · **Depende de:** T6.3, T6.4, T5.3, T4.4, T4.6 · **Esforço:** G
**Entregáveis:** serviço `planner`; prompt canônico no Apêndice A.5 (→ `content/prompts/planner.txt`); tela "Hoje" v2

**Critérios de aceite**
- [ ] Gera o plano do dia (60 min, configurável) a partir de: cards vencidos, atividades pendentes, nós mais fracos (`ewma_mastery`), os últimos 4/3/2 e os dias de fricção humana (calendário da §8).
- [ ] Respeita **25/25/25/25 com ±5 pp na semana** e registra o tempo real gasto em cada pilar.
- [ ] Inclui o minigame de palavras (`word_game`, pilar estudo, ~5 min) nos dias com palavras vencidas ou novas.
- [ ] Intercala tópicos e não repete a mesma atividade em mais de 2 dias seguidos.
- [ ] Cada item explica em português por que está no plano, com link para o erro de origem.
- [ ] A tela "Hoje" v2 usa o plano. Há métrica de aderência semanal.
- [ ] Testes: planos para 3 perfis sintéticos (fonética fraca, sintaxe fraca, fluência fraca) priorizam o certo.

**Prompt**
```text
Papel: backend + pedagogo. Implemente o planejador diário segundo content/protocols/daily_plan.yaml e a §4.4 do
ROADMAP. A parte determinística (orçamento de tempo por pilar, fila FSRS, regras de intercalação) fica em código; o LLM
(prompt do Apêndice A.5, structured output) só escolhe e explica as atividades dentro desse orçamento.
Use os error_nodes mais fracos, as atividades pendentes e os dias de fricção humana. Registre o tempo real por pilar e
mostre a aderência na tela Hoje v2. Teste com 3 perfis sintéticos.
```

#### T7.2 · Evolução CEFR: snapshots + *mastery gates*
**Agente:** backend · **Depende de:** T6.3 · **Esforço:** M
**Entregáveis:** *job* semanal `cefr_snapshot`; índice de interferência PB→EN; *mastery gates*

**Critérios de aceite**
- [ ] Toda semana grava `cefr_snapshots` com `cefr_pron`, `cefr_fluency`, `cefr_grammar`, `cefr_vocab`, `cefr_coherence`, `pb_interference_index` e `filler_rate_per_100w`.
- [ ] A fonte é o `cefr_score` do Speechace quando ligado. Senão, uma rubrica própria (Azure + métricas + LLM), documentada como ADR na §R3.
- [ ] O índice de interferência PB→EN tem fórmula documentada (recorrência ponderada das 8 taxonomias, normalizada por palavras faladas).
- [ ] *Mastery gate*: avançar de unidade ou nível exige N demonstrações consistentes (config). O conceito vem do Sotto; a implementação é própria.
- [ ] A série histórica é exportável em CSV.

**Prompt**
```text
Papel: backend. Crie o job semanal de snapshots CEFR (K2 §3.1, tabela cefr_snapshots) e documente como ADR na §R3 como cada sub-score é obtido (Speechace cefr_score quando o perfil ultra estiver ligado; caso
contrário, rubrica própria sobre Azure + métricas de fluência + avaliação LLM estruturada, sempre citando amostras).
Defina e implemente o índice de interferência PB→EN. Implemente mastery gates no currículo do FreeLingo (conceito
Sotto, código próprio): N demonstrações consistentes antes de avançar. Exportação CSV. Testes.
```

#### T7.3 · Ponte Anki + asbplayer
**Agente:** backend · **Depende de:** T3.2, T3.4, T3.6 · **Esforço:** M
*(Posta aqui por prioridade; o DAG permitiria a Onda 4.)*
**Entregáveis:** cliente AnkiConnect; exportação de cards; importação de frases mineradas; ADR de sincronização (§R3)

**Critérios de aceite**
- [ ] Conecta ao AnkiConnect local (porta 8765) ou ao `anki-connect-server` *headless* (config).
- [ ] **Exportação:** `spoken_cards` → `addNote` + `storeMediaFile` (MP3), num *note type* próprio (frente: pista em português; verso: frase + áudio + IPA + dica PB). Grava o `anki_note_id` e é idempotente.
- [ ] **Importação:** frases mineradas pelo asbplayer (deck configurado), via `findNotes` + `notesInfo`, viram candidatas a card e alvos de reinjeção.
- [ ] Notas de **palavra** (deck de vocabulário configurado; ex.: o campo *Word* do asbplayer/Yomitan) entram no banco de palavras (`source = mining`) pelo serviço da T3.6, com deduplicação.
- [ ] Sem agendamento duplo conflitante. Recomendado: o app é a fonte da verdade, as revisões feitas no Anki voltam como logs `anki_mobile` (via `getReviewsOfCards`) e o deck espelho não conta duas vezes.
- [ ] Teste manual com um Anki real, documentado na §R6 (passo a passo).

**Prompt**
```text
Papel: backend. Construa a ponte bidirecional com o Anki (K2 §Fase 5): exporte spoken_cards via
AnkiConnect (addNote + storeMediaFile em MP3, note type próprio, idempotente pelo anki_note_id) e importe as frases
mineradas no asbplayer (findNotes + notesInfo) como candidatas a card/reinjeção. Siga o ADR-005: o app é a fonte da
verdade; importe as revisões do Anki como logs mode=anki_mobile para o FSRS do app, sem contagem dupla.
Documente o setup do asbplayer (Ctrl+Shift+X) e do AnkiConnect na §R6 do ROADMAP, com teste manual.
```

#### T7.4 · Episódio diário em áudio
**Agente:** voz + backend · **Depende de:** T3.2, T3.4, T6.3 · **Esforço:** M
**Entregáveis:** *job* matinal `daily_episode`; player no "Hoje"; download em MP3

**Critérios de aceite**
- [ ] Gera um roteiro de ~5 min (LLM, structured) costurando os **10 cards vencidos do dia**, as suas notas de trabalho (campo "notas do dia") e 1 *chunk* pragmático.
- [ ] Áudio em diálogo com 2 vozes, com **pausas marcadas** para você repetir (*shadowing* leve).
- [ ] Disponível na tela "Hoje" e em MP3 para ouvir no trânsito.
- [ ] Custo diário registrado e abaixo do limite da config.

**Prompt**
```text
Papel: voz + backend. Implemente o episódio diário (conceito Sotto, código próprio): toda manhã, gere um roteiro de
~5 min em diálogo que use naturalmente os 10 cards vencidos do dia, as notas de trabalho que o usuário colou e um
chunk pragmático da semana. Insira pausas para repetição. Sintetize com 2 vozes (tts_reference/tts_hvpt), publique no
"Hoje" e ofereça MP3. Registre custo e respeite o limite diário.
```

#### T7.5 · Dossiê para tutor humano + conversas humanas no ciclo
**Agente:** backend + frontend · **Depende de:** T6.3, T4.2 · **Esforço:** M
**Entregáveis:** gerador de dossiê (Markdown/PDF); roteiros Toastmasters/Episoden; formulário pós-sessão humana; *upload* de gravação

**Critérios de aceite**
- [ ] Em 1 clique gera um dossiê com:
  - os **5 erros fósseis** mais persistentes (recorrência × tempo);
  - **3 trechos de áudio reais**;
  - as métricas da semana;
  - 3 perguntas sugeridas para o professor.
- [ ] Roteiros gerados a partir dos seus temas: discurso Toastmasters (Pathways, 5–7 min) e 5 tópicos para rodadas de 7 min no Episoden.
- [ ] Formulário pós-sessão humana ("o que travou", correções recebidas) vira insight manual e entra no **mesmo pipeline** (T6.3), gerando cards e atividades.
- [ ] **Upload de gravação** de uma conversa humana, **com consentimento**: diarização + verbatim + CAPT **só da sua voz** → sintetizador.
- [ ] Revisão de privacidade: o dossiê exporta só o necessário.

**Prompt**
```text
Papel: backend + frontend. Feche a ponte com humanos (princípio P8):
(1) Dossiê em Markdown/PDF para o professor CELTA/DELTA: 5 erros fósseis (recorrência × tempo), 3 clipes reais,
    métricas e perguntas sugeridas.
(2) Roteiros de Toastmasters e Episoden a partir dos temas do usuário.
(3) Formulário pós-sessão humana que vira insight manual no pipeline T6.3.
(4) Upload de gravação de conversa humana (exija confirmação de consentimento) com diarização; processe só a voz do
    usuário pelas Trilhas 2 e 3.
Revise a privacidade: nada além do necessário no dossiê.
```

---

### Onda 8 — Auto-calibração e painel (S11)

#### T8.1 · Otimizador FSRS pessoal
**Agente:** backend · **Depende de:** T6.2, T4.6 · **Esforço:** M
**Entregáveis:** *job* semanal `fsrs_optimize`; histórico de parâmetros; *rollback*

**Critérios de aceite**
- [ ] Roda quando houver **≥ 512 revisões inter-dias** e, depois, a cada +20% de novas revisões. Usa `Optimizer(review_logs).compute_optimal_parameters()`.
- [ ] Só promove os novos parâmetros se o *log-loss* (validação temporal) for **menor** que o atual. Guarda o histórico de parâmetros e métricas.
- [ ] A política por modo está documentada. Recomendado: incluir `spontaneous_live` e `anki_mobile`, excluir `shadowing_take`.
- [ ] *Rollback* em 1 comando. Antes de 512 revisões, mostra "dados insuficientes" no painel.
- [ ] O preset `words` (minigame) é otimizado **separadamente** do preset `spoken`, com o mesmo critério (≥ 512 revisões inter-dias e log-loss menor).

**Prompt**
```text
Papel: backend. Implemente a auto-otimização do FSRS (K2 §3.3 e Fase 5): job semanal sobre
spoken_review_logs; ao passar de 512 revisões inter-dias (e a cada +20%), calcule novos parâmetros com o fsrs-optimizer
e promova-os só se o log-loss em validação temporal melhorar. Versione os parâmetros, permita rollback e documente
quais modos de revisão entram no treino. Testes com logs sintéticos.
```

#### T8.2 · Painel de evolução + auditoria mensal
**Agente:** frontend + backend · **Depende de:** T7.2, T2.3, T4.6 · **Esforço:** G
**Entregáveis:** tela "Evolução"; *job* mensal de auditoria multimodelo

**Critérios de aceite**
- [ ] Gráficos semanais de:
  - WPM, MLR e *fillers*/100;
  - índice PB→EN e sub-scores CEFR;
  - retenção FSRS real vs. alvo;
  - tempo por pilar;
  - custo em R$/h.
- [ ] *Confidence Trend*: média móvel de 5 frases (inspirado no EchoWise, MIT, com atribuição).
- [ ] **Baseline (H1) vs. re-gravações (H6)** lado a lado, com áudio + métricas.
- [ ] Auditoria mensal: OpenRouter Fusion, ou N modelos + juiz (Apêndice A.6), sobre 3 gravações do mês. O resultado vai para `cefr_snapshots.fusion_audit_md`, junto com o plano das 4 semanas seguintes.
- [ ] Mostra também **o que piorou** (sem painel de vaidade).
- [ ] Evolução do banco de palavras: faixas Dominada / Consolidando / Aprendendo ao longo do tempo, tempo de reação mediano no minigame e recordes, com link para o ranking da T4.6.

**Prompt**
```text
Papel: frontend + backend. Construa o painel de evolução com as séries de cefr_snapshots, utterances, review logs e
telemetria. Siga a skill de visualização do projeto se houver; caso contrário, gráficos simples e legíveis, sem
gamificação. Inclua o Confidence Trend (EchoWise MIT, atribuição), a comparação baseline × re-gravações e a auditoria
mensal multimodelo (prompt do Apêndice A.6; painel de modelos + juiz) que grava o texto em cefr_snapshots.fusion_audit_md e o plano das 4 semanas
seguintes. Mostre pioras com a mesma ênfase que as melhoras.
```

---

### Onda 9 — Endurecimento (S12)

#### T9.1 · E2E do ciclo fechado + checklist das armadilhas
**Agente:** qa · **Depende de:** T4.1, T4.5, T4.6, T6.1, T7.1–T7.5, T8.1, T8.2 · **Esforço:** G
**Entregáveis:** suíte E2E (`eval/e2e/`); checklist na §R4.6; resultado final de latência e custo na §R4.1

**Critérios de aceite**
- [ ] E2E automatizado com áudio do golden set:
  1. erro na conversa;
  2. verbatim preserva o erro;
  3. CAPT detecta;
  4. insight citado;
  5. card com áudio;
  6. revisão oral com nota objetiva;
  7. reinjeção;
  8. uso espontâneo;
  9. FSRS avança.
- [ ] E2E do minigame: cadastrar uma palavra → enriquecimento e distratores validados → jogar (escuta → tradução) → o FSRS `words` reagenda → o ranking atualiza.
- [ ] Checklist das 6 armadilhas (K2 §5) na §R4.6, cada uma com evidência:
  1. zero modelos OpenAI legados;
  2. OpenRouter só para LLM de texto;
  3. VAD local antes do STT pago;
  4. prosódia Azure só via SDK en-US, e timestamps nunca vindos do `gpt-live-transcribe`;
  5. hash do prefixo estável (KV cache);
  6. H3/H4 ativos (fricção humana semanal).
- [ ] Latência p50/p95 por modo e custo/h real vs. estimado (§2.5) registrados na §R4.1.
- [ ] Cada falha vira uma issue com o ID da tarefa de origem.

**Prompt**
```text
Papel: qa. Prove que o ciclo fechado funciona ponta a ponta (ROADMAP §4) com uma suíte E2E automatizada que usa áudios
do golden set (erro conhecido → card → revisão → reinjeção → avanço no FSRS). Verifique as 6 armadilhas do K2 §5 com evidência concreta (grep, hashes, logs, telemetria) na §R4.6 do ROADMAP. Registre na §R4.1 o resultado final
de latência e custo real vs. estimado. Abra uma issue para cada falha, apontando a tarefa responsável.
```

#### T9.2 · Operação: backup, privacidade, custos, runbook
**Agente:** infra · **Depende de:** T8.2, T7.3 · **Esforço:** M
**Entregáveis:** backups; política de retenção; deploy de uso diário; runbook na §R6

**Critérios de aceite**
- [ ] Backup diário de Postgres + MinIO, com **restauração testada**.
- [ ] Retenção de áudio configurável (ex.: brutos por 90 dias; trechos de cards e dossiês preservados) e botão "apagar meus áudios".
- [ ] Segredos fora do git (varredura com gitleaks no CI) e rotação de chaves documentada.
- [ ] Deploy de uso diário (VPS + HTTPS ou máquina local + Tailscale) e procedimento de atualização a partir do *upstream* (`git fetch upstream` + merge + testes).
- [ ] Runbook na §R6: os seus 60 min mapeados tela a tela (§4.4) e o que fazer quando algo falhar.

**Prompt**
```text
Papel: infra. Deixe o sistema operável no dia a dia: backups testados, retenção e exclusão de áudio, varredura de
segredos, deploy estável com HTTPS para usar no celular e um procedimento de merge mensal do upstream do FreeLingo com
a suíte de testes. Escreva na §R6 do ROADMAP, em português simples, a rotina de 60 min tela a tela e o que fazer se
voz, CAPT ou algum provedor falhar (cair para o perfil lite).
```

---

## 8. Trilha humana (você)

O software é o laboratório; quem fica fluente é você. **Não espere 12 semanas para começar.**

#### H1 · Baseline + metas (Onda 0, ~1 h)
- [ ] Grave 4 amostras (de preferência com o mesmo microfone que você vai usar no dia a dia):
  1. 2 min de fala livre sobre o seu trabalho;
  2. leitura de um parágrafo com pares mínimos (use o roteiro da §R4.3 se já existir; senão, qualquer texto de ~150 palavras);
  3. 3 min de *role-play* recusando um prazo, com qualquer IA de voz;
  4. um 4/3/2 sobre um tema familiar.
- [ ] Faça o nivelamento do FreeLingo assim que a T0.2 terminar.
- [ ] Preencha a §R7: horas/semana, data-alvo para o C1 e situações-alvo (reuniões, entrevistas, apresentações…).
- [ ] Grave também as frases com erros deliberados que a T1.2 pedir.

#### H2 · Protocolo diário com ferramentas prontas (Onda 0 → sempre)
Use o "Stack B" de K1 §6 enquanto o app não fica pronto:
- **Anki (FSRS) + asbplayer** para input e mineração;
- **shadowing** no asbplayer;
- **Gemini Live** ou **ChatGPT Voice** com o prompt anti-bajulação do [Apêndice A.7](#a7-prompt-de-uso-imediato-gemini-live--chatgpt-voice-h2);
- ELSA ou BoldVoice (opcional) para fonemas.

Cada bloco migra para o app quando a tarefa correspondente ficar pronta:

| Bloco | Migra quando ficar pronta |
| :-- | :-- |
| Revisão | T4.3 |
| 4/3/2 | T5.3 |
| Shadowing e pares mínimos | T6.4 |
| Plano diário | T7.1 |
| Anki | T7.3 (ponte) |
| Vocabulário | T3.6 (banco) e T4.6 (minigame) |

- [ ] Critério: ≥ 5 dias/semana com os 60 min registrados (planilha simples até a T4.4 existir).
- [ ] A partir da T3.6, cadastre no banco as palavras novas que encontrar no dia. A partir da T4.6, jogue o minigame ~5 min por dia (ou deixe o plano da T7.1 decidir).

#### H3 · Fricção humana I: Episoden (a partir da S2)
- [ ] 3×/semana, 2–3 chamadas de 7 min.
- [ ] Depois de cada dia, anote 1 coisa que travou. Quando a T7.5 existir, ela vira insight pelo formulário.

#### H4 · Fricção humana II: tutor certificado + Toastmasters (a partir da S4)
- [ ] 1 h/semana com professor **CELTA/DELTA** (italki), levando o dossiê (T7.5) quando existir.
- [ ] Visite 2 clubes Toastmasters online em inglês e filie-se. Faça o 1º discurso (*Ice Breaker*) até a S10.

#### H5 · Ritual semanal (a partir da S4; 20 min no domingo)
- [ ] Revisar o relatório da semana e o painel.
- [ ] Aceitar, editar ou descartar cards pendentes.
- [ ] Escolher o tema 4/3/2 da semana e ajustar a §R7.

#### H6 · Re-gravação do baseline (S4, S8 e S12)
- [ ] Repetir o H1 com os **mesmos roteiros** e comparar no painel (T8.2); registre na §R7. Esta é a prova real de evolução.

---

## 9. Métricas de sucesso

**Aprendizado** (comparado com o baseline H1; metas iniciais, recalibrar na S4):

| Métrica | Meta em 12 semanas |
| :-- | :-- |
| *Fillers* por 100 palavras (fala livre) | −30% |
| WPM em fala livre / *mean length of run* | +15% / +20% |
| Índice de interferência PB→EN | −25% |
| Retenção real do FSRS | 0,88–0,92 |
| Cards reinjetados usados espontaneamente com sucesso em até 3 sessões | ≥ 60% |
| Aderência | ≥ 5 dias/semana; Quatro Pilares em 25% ±5 pp |
| Fricção humana | ≥ 2 interações humanas/semana |
| Sub-scores CEFR (snapshots + auditoria mensal) | Tendência de alta em ≥ 3 de 5 |
| Banco de palavras (minigame) | ≥ 70% das palavras cadastradas há 30+ dias em "consolidando" ou "dominada"; tempo de reação mediano na escuta −20% em 8 semanas |

**Sistema:**

| Métrica | Meta |
| :-- | :-- |
| Latência p50 medida de SP | Modo A < 800 ms; Modo B < 500 ms |
| *Cache hit* no OpenRouter (sessões de 15+ turnos) | ≥ 75% |
| Reavaliação de *take* (p50) | < 2 s |
| Preservação de erros no verbatim | ≥ 90% |
| Precisão dos achados fonéticos | ≥ 80% |
| Recall sintático do sintetizador | ≥ 75% |
| Achados inventados em sessão nativa | 0 |
| Distratores ambíguos no minigame (duas respostas certas) | 0 nos testes; < 1% de reportes no uso |
| Custo mensal | Dentro do teto do perfil ativo (§2.5) |

---

## 10. Riscos e armadilhas

| Risco | Mitigação | Onde |
| :-- | :-- | :-- |
| Premissas da Parte III erradas (modelos, preços, versões inexistentes) | Verificação antes de codar; IDs só em config | T0.1, T1.1 |
| Desligamento dos áudios legados da OpenAI (06/01 e 26/02/2027) | `grep` + proibição no preâmbulo + checklist | T0.2, T9.1 |
| Licenças: AGPL na base; doadores sem licença ou PolyForm | Política da §2.2 + `THIRD_PARTY_NOTICES.txt`; rota MIT se houver plano comercial | Todas |
| Ilusão de fluência / platô de 8–12 semanas só com IA | H3/H4 obrigatórios + métricas objetivas + re-gravações | H3, H4, H6, T8.2 |
| LLM inventando diagnóstico de pronúncia | Princípio P3, validador "só evidência", teste de alucinação | T3.5, T6.3 |
| Normalização por intenção apagando erros | Trilha verbatim separada | T4.2 |
| Custos fora de controle (silêncio no Deepgram, Speechace fixo, Realtime caro) | VAD local, flags, teto mensal com bloqueio | T2.3, T3.3, T5.2 |
| Latência real maior que a estimada | Telemetria desde a T3.3; Modo B para fluência; worker em us-east | T2.3, T3.3, T4.1 |
| Cache KV invalidado por dados voláteis no prefixo | Prefixo byte-idêntico + teste de hash | T2.4, T4.5, T9.1 |
| Agendamento duplo Anki × app | ADR-005: o app é a fonte da verdade; revisões do Anki entram como logs | T1.1, T7.3 |
| Privacidade dos áudios (seus e de terceiros) | Retenção configurável, "apagar meus áudios", consentimento no upload | T7.5, T9.2 |
| *Upstream* do FreeLingo muda e quebra o fork | Merge mensal com a suíte de testes; CODEMAP atualizado | T9.2 |
| Distratores ambíguos: homófonos na escuta, sinônimos na tradução | Exclusão de homófonos e traduções aceitas, validação A.9, botão "opção ambígua" no jogo | T3.6, T4.6 |
| Nota de pronúncia de palavra isolada pouco confiável (Azure por palavra r = 0,62; falsos positivos) | Upgrade opcional atrás de flag; não afeta o FSRS até validar no golden set (ADR-012) | T6.5 |
| O projeto engolir o tempo de estudo | H2 desde o Dia 1; cada onda entrega valor utilizável; dá para parar em qualquer onda | §5.3, §8 |

---

# Parte II — Registros vivos

Estas seções são preenchidas durante a execução, **só entre os marcadores**, por quem a matriz de posse (§6.3) autoriza. Elas substituem qualquer documento avulso: verificação, mapa de código, ADRs, medições, execução, operação e metas.

## R1. Verificação de premissas

*Responsável: T0.1. Prevalece sobre a Parte III em fatos (modelos, preços, versões).*

<!-- BEGIN:R1 -->
*Verificação executada em 01/12/2026 com fontes primárias: API do GitHub (`gh api`), catálogo público do OpenRouter (`/api/v1/models` e `openapi.json`), documentação e páginas de preço dos provedores, API PTAX do Banco Central e o próprio código do upstream. Onde não havia fonte primária, o status é ❌ e a coluna "Valor real" diz o que foi checado. Benchmarks de terceiros aparecem como "não verificável" com a origem.*

| Premissa | Status | Valor real | Fonte (URL) | Data |
| :-- | :-: | :-- | :-- | :-- |
| `[Base]` `artcc/freelingo` existe e está ativo | ✅ confirmado | 329★ · 86 forks · 0 issues abertas · branch `main` · último push 2026-11-28T17:35Z | https://github.com/ArtCC/freelingo | 2026-12-01 |
| `[Base]` licença AGPL-3.0 | ✅ confirmado | `license.spdx_id = AGPL-3.0`; texto AGPLv3 na raiz | https://github.com/ArtCC/freelingo/blob/main/LICENSE | 2026-12-01 |
| `[Base]` versão e release atuais | ✅ confirmado | v1.14.25, publicada 2026-11-28T17:36Z | https://github.com/ArtCC/freelingo/releases/tag/v1.14.25 | 2026-12-01 |
| `[Base]` stack Next.js 16 + FastAPI + PostgreSQL 16 + Redis 7 | ✅ confirmado | `next 16.4.6`, `react 19.3.1`; FastAPI 0.163.2; `postgres:16-alpine`, `redis:7-alpine` | https://github.com/ArtCC/freelingo/blob/main/frontend/package.json | 2026-12-01 |
| `[Base]` execução por Docker Compose (`docker compose up -d`) | ✅ confirmado | README Opção A; o compose sobe 6 serviços e usa imagens pré-construídas `ghcr.io/artcc/freelingo-{backend,frontend}` (pull, não build local) + `kokoro` e `whisper` | https://github.com/ArtCC/freelingo/blob/main/docker-compose.yml | 2026-12-01 |
| `[Base]` backend em Python (para acoplar Pipecat, py-fsrs, Azure SDK) | ✅ confirmado | Python 3.14 (`target-version = "py314"`), FastAPI; README anuncia Python 3.14 | https://github.com/ArtCC/freelingo/blob/main/backend/pyproject.toml | 2026-12-01 |
| `[Base]` currículo CEFR A1–C2 + nivelamento determinístico | ✅ confirmado | Módulos `curriculum_a1..c2.py`; README: "Quiz scoring and study-plan scheduling are deterministic" | https://github.com/ArtCC/freelingo/blob/main/README.md | 2026-12-01 |
| `[Base]` 50 role-plays | ✅ confirmado | Exatamente 50 entradas `Situation(...)` em `backend/app/data/situations.py` | https://github.com/ArtCC/freelingo/blob/main/backend/app/data/situations.py | 2026-12-01 |
| `[Base]` voz via `/ws/conversation` | ✅ confirmado | Rotas WebSocket em `backend/app/routers/conversation.py` | https://github.com/ArtCC/freelingo/blob/main/backend/app/routers/conversation.py | 2026-12-01 |
| `[Base]` SM-2 nos flashcards (a trocar por FSRS) | ✅ confirmado | `sm2_update(card, quality)` com `ease_factor` e `interval` em `backend/app/services/flashcard_sm2.py` | https://github.com/ArtCC/freelingo/blob/main/backend/app/services/flashcard_sm2.py | 2026-12-01 |
| `[Base]` JWT com refresh em Redis | ✅ confirmado | `await redis.setex(f"refresh:{refresh_token}", ttl, str(user.id))` em `routers/auth.py:131` | https://github.com/ArtCC/freelingo/blob/main/backend/app/routers/auth.py | 2026-12-01 |
| `[Base]` `ep.user_id` = `uuid` | ⚠️ diferente | Upstream `users.id` é `Integer` autoincrement (`backend/app/models/user.py:15`); logo `ep.user_id` = `integer` FK → `users.id` (ADR-014 já aplicado) | https://github.com/ArtCC/freelingo/blob/main/backend/app/models/user.py | 2026-12-01 |
| `[Doadores]` `wzsyyh/SpeaKoach` existe, MIT | ✅ confirmado | MIT · 9★ · v0.3.1 · último commit 2026-07-21T09:52Z | https://github.com/wzsyyh/SpeaKoach | 2026-12-01 |
| `[Doadores]` SpeaKoach é Python (mesma linguagem do backend) | ✅ confirmado | Pacote `speakcoach` + `speakcoach_api` (FastAPI), `faster-whisper`, `transformers`, `torch`; a UI vive em `web/` (o GitHub rotula o repo como TypeScript por causa do frontend) | https://github.com/wzsyyh/SpeaKoach/blob/main/pyproject.toml | 2026-12-01 |
| `[Doadores]` SpeaKoach: CAPT local wav2vec2 + CTC + GOP | ✅ confirmado | `speakcoach/pronunciation/{phoneme_model,gop,align,g2p,l1_errors}.py` (wav2vec2 + CTC + GOP) | https://github.com/wzsyyh/SpeaKoach/blob/main/speakcoach/pronunciation/gop.py | 2026-12-01 |
| `[Doadores]` SpeaKoach: Estúdio de Takes | ✅ confirmado | README: cada elocução vira *take* numerado com nota de pronúncia, rebobinável e refazível | https://github.com/wzsyyh/SpeaKoach#readme | 2026-12-01 |
| `[Doadores]` SpeaKoach: 3 registros casual/native/formal | ✅ confirmado | README: reescritas "casual, native, and formal" após cada elocução | https://github.com/wzsyyh/SpeaKoach#readme | 2026-12-01 |
| `[Doadores]` SpeaKoach: atividade recente | ⚠️ diferente | Último commit 2026-07-21 (≈4,4 meses antes de 01/12/2026); última release v0.3.1, de 2026-07-21 | https://github.com/wzsyyh/SpeaKoach/commits/main | 2026-12-01 |
| `[Doadores]` SpeaKoach: forma de execução | ✅ confirmado | `docker compose up -d` → http://localhost:8000; ou `make install && make dev` com uv + pnpm + espeak-ng + ffmpeg | https://github.com/wzsyyh/SpeaKoach#get-started | 2026-12-01 |
| `[Doadores]` `pretzelai/openlingo` existe, MIT | ✅ confirmado | MIT · 224★ · 47 forks · 6 issues abertas · **sem nenhuma release** | https://github.com/pretzelai/openlingo | 2026-12-01 |
| `[Doadores]` openlingo = Next.js 16 + Bun + Drizzle + Vercel AI SDK 6 | ✅ confirmado | `next 16.1.6`, `react 19.2.3`, `ai ^6.0.86`, `drizzle-orm ^0.45.1`, scripts com `bun` | https://github.com/pretzelai/openlingo/blob/main/package.json | 2026-12-01 |
| `[Doadores]` openlingo = `ts-fsrs` v6 (FSRS-7 + otimizador Rust/WASM) | ❌ não encontrado | Nenhuma dependência `ts-fsrs` no `package.json`; o README declara SRS = **SM-2**. `refactor_rust/` é a reescrita do app, não um otimizador FSRS | https://github.com/pretzelai/openlingo/blob/main/package.json | 2026-12-01 |
| `[Doadores]` openlingo: atividade recente | ⚠️ diferente | Último commit 2026-05-15 (≈6,5 meses); repositório em refatoração (`refactor_rust/`, `refactor_cloudflare/`) | https://github.com/pretzelai/openlingo/commits/main | 2026-12-01 |
| `[Doadores]` openlingo: ferramentas agênticas readMemory/addMemory/rewriteAllMemory/createUnit/readArticle | ✅ confirmado | Tabela "AI Tools" do README (inclui ainda `srs`, `presentExercise`, `addWordsToSrs`, `switchLanguage`) | https://github.com/pretzelai/openlingo#readme | 2026-12-01 |
| `[Doadores]` openlingo: forma de execução | ✅ confirmado | `bun install` → `bun run db:up` (PostgreSQL via Docker) → `db:migrate` → `db:seed` → `bun run dev` | https://github.com/pretzelai/openlingo#getting-started | 2026-12-01 |
| `[Doadores]` `hujiulin/EchoWise` MIT | ✅ confirmado | MIT · 5★ · último push 2026-07-16 | https://github.com/hujiulin/EchoWise | 2026-12-01 |
| `[Doadores]` `mauroturner/local-ai-english-tutor` sem licença | ✅ confirmado | API do GitHub devolve `license: null` (nenhum arquivo de licença) | https://github.com/mauroturner/local-ai-english-tutor | 2026-12-01 |
| `[Doadores]` `affromero/Sotto` = PolyForm Noncommercial | ✅ confirmado | `LICENSE` = PolyForm Noncommercial 1.0.0 (o GitHub reporta `NOASSERTION` por não reconhecer o SPDX) | https://github.com/affromero/Sotto/blob/main/LICENSE | 2026-12-01 |
| `[Doadores]` `Halleck45/OpenPronounce` AGPL-3.0 (≤0.4 MIT) | ⚠️ diferente | Repositório **renomeado** para `OpenPronounce/OpenPronounce` (o caminho antigo redireciona); AGPL-3.0 · 261★ · ativo (2026-11-27). A exceção "≤0.4 MIT" não foi verificada | https://github.com/OpenPronounce/OpenPronounce | 2026-12-01 |
| `[Custo]` `fx_brl_per_usd: 5.57` | ✅ confirmado | PTAX venda 5,5686 em 01/12/2026 (compra 5,5680); 5,5430 em 27/11/2026 — o valor do ROADMAP está a 0,02% | https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/CotacaoDolarDia(dataCotacao=@dataCotacao)?@dataCotacao='12-01-2026'&$top=100&$format=json | 2026-12-01 |
| `[LLM]` `voice_fast` → `google/gemini-3.1-flash-lite` existe | ✅ confirmado | Existe no catálogo OpenRouter; contexto 1.048.576; suporta `structured_outputs` | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[LLM]` `voice_fast` custo 0,45 in / 2,70 out | ⚠️ diferente | US$ 0,25 in / 1,50 out / 0,025 cache-read por 1M tokens | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[LLM]` `voice_fast` alt `anthropic/claude-haiku-5.5` | ✅ confirmado | Existe; US$ 0,10 in / 0,50 out / 0,01 cache-read (mais barato que o Gemini 3.1 Flash Lite) | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[LLM]` "tier Priority; TTFT P50 0,47 s" (Gemini 3.1 Flash Lite) | ❌ não encontrado | Nenhum TTFT publicado pelo provedor no catálogo; é benchmark de terceiro (K2) — não verificável | https://openrouter.ai/models?q=gemini-3.1-flash-lite | 2026-12-01 |
| `[LLM]` "TTFT P50 0,72 s" (claude-haiku-5.5) | ❌ não encontrado | Idem: sem métrica de latência na fonte primária — não verificável | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[LLM]` `voice_nuance` → `anthropic/claude-sonnet-4.6`, custo 3,00/15,00/0,30 | ✅ confirmado | Existe; US$ 3,00 in / 15,00 out / 0,30 cache-read — bate exatamente | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[LLM]` comparação exigida com `claude-sonnet-5.5` | ✅ confirmado | Existe e é **mais barato e mais novo**: US$ 2,00 in / 10,00 out / 0,10 cache-read; contexto 1.000.000 | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[LLM]` `voice_openai` → `gpt-6.2-sol` existe | ✅ confirmado | Modelo OpenAI vigente: standard US$ 2,00 in / 10,00 out; **Fast mode** US$ 4,00 / 20,00 (Priority foi renomeado para Fast em 30/07/2026) | https://platform.openai.com/docs/pricing | 2026-12-01 |
| `[LLM]` `voice_openai` cache-read 0,20 | ⚠️ diferente | Cache-read = US$ 0,10 por 1M (o 0,20 é o valor do Fast mode) | https://platform.openai.com/docs/pricing | 2026-12-01 |
| `[LLM]` `diagnostic_frontier` → `anthropic/claude-fable-5.2` existe | ✅ confirmado | Existe; US$ 8,00 in / 40,00 out; suporta `response_format` e `structured_outputs` | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[LLM]` `claude-fable-5.2` cache-read 0,40 | ⚠️ diferente | Cache-read = US$ 0,20 por 1M (metade do valor do ROADMAP) | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[LLM]` alt `openai/gpt-6.2-astra` | ✅ confirmado | Existe; US$ 8,00 / 40,00 / cache-read 0,40 — idêntico no OpenRouter e na OpenAI | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[LLM]` alt `anthropic/claude-opus-5.5` | ✅ confirmado | Existe; US$ 4,00 / 20,00 / cache-read 0,20 | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[Voz]` `realtime` → `gpt-realtime-2.1` existe na OpenAI | ✅ confirmado | Existe; áudio US$ 32,00 in / 64,00 out / 0,40 cached por 1M; texto 4,00/24,00; é o substituto oficial de `gpt-realtime` (desliga 2027-01-20) | https://platform.openai.com/docs/pricing | 2026-12-01 |
| `[Voz]` `realtime` custo 32/64 por 1M de áudio | ✅ confirmado | Bate exatamente com a tabela oficial | https://platform.openai.com/docs/pricing | 2026-12-01 |
| `[Voz]` `gpt-realtime-2.1` não passa pelo OpenRouter | ✅ confirmado | O catálogo OpenRouter não tem nenhum id `*realtime*`; só `openai/gpt-audio` e `openai/gpt-audio-mini` (modelos de áudio, não S2S) | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[Voz]` Realtime `semantic_vad` com `eagerness` | ✅ confirmado | `session.audio.input.turn_detection = {type: "semantic_vad", eagerness: "auto"}`; valores `low`/`high`, default `auto` | https://platform.openai.com/docs/guides/realtime-vad | 2026-12-01 |
| `[Voz]` Realtime `conversation: "none"` no `session` | ⚠️ diferente | O campo existe, mas em `response.create` → `response.conversation: "none"` (resposta *out-of-band*, fora da conversa padrão). Não é parâmetro de sessão | https://platform.openai.com/docs/guides/realtime-conversations | 2026-12-01 |
| `[Voz]` Pipecat/LiveKit suportam o Realtime + semantic_vad | ✅ confirmado | `src/pipecat/services/openai/realtime/events.py` e `livekit-agents/livekit/agents/llm/_realtime/openai.py` tratam `semantic_vad` | https://github.com/pipecat-ai/pipecat | 2026-12-01 |
| `[Voz]` Pipecat tem LiveKitTransport, ParallelPipeline, Flows e Smart Turn v3.2 | ✅ confirmado | `transports/livekit/transport.py`, `pipeline/parallel_pipeline.py`, `flows/`, `audio/turn/smart_turn/local_smart_turn_v3.py` — que carrega o modelo empacotado `smart-turn-v3.2-cpu.onnx`; BSD-2-Clause; release v1.17.0 (2026-11-22) | https://github.com/pipecat-ai/pipecat/blob/main/src/pipecat/audio/turn/smart_turn/local_smart_turn_v3.py | 2026-12-01 |
| `[Voz]` LiveKit Cloud tem borda em São Paulo | ✅ confirmado | "br → São Paulo, Brazil" na tabela de locations da LiveKit Cloud | https://docs.livekit.io/deploy/admin/regions/endpoints/ | 2026-12-01 |
| `[Voz]` Agent Worker em `us-east` | ✅ confirmado | `us-east` e `eu-central` são as regiões de agent deployment documentadas (`lk agent create --region us-east`); a região não pode ser mudada depois da criação | https://docs.livekit.io/deploy/admin/regions/agent-deployment/ | 2026-12-01 |
| `[Voz]` "worker em SP custaria ~+235 ms/turno" | ❌ não encontrado | Não existe região de *agent compute* na América do Sul documentada (só us-east/eu-central); o número não tem fonte primária — não verificável | https://docs.livekit.io/deploy/admin/regions/agent-deployment/ | 2026-12-01 |
| `[STT]` `stt_stream` → Deepgram `flux` | ⚠️ diferente | IDs reais: `flux-general-en` e `flux-general-multi` (não existe modelo chamado apenas `flux`) | https://developers.deepgram.com/docs/flux | 2026-12-01 |
| `[STT]` `stt_stream` custo 0,0077/min | ⚠️ diferente | Flux STT English = US$ 0,0065/min pay-as-you-go (0,0077 é o preço anterior, ainda exibido riscado); Multilingual 0,0078 | https://deepgram.com/pricing | 2026-12-01 |
| `[STT]` alt `assemblyai/universal-3.6-pro` | ❌ não encontrado | Não existe. Modelos AssemblyAI vigentes: `assemblyai-stt-3-7` (padrão para contas novas desde 17/11/2026) e `universal-2` | https://www.assemblyai.com/docs/api-reference/transcripts/submit | 2026-12-01 |
| `[STT]` alt `nari/qwen3-asr-fast` | ❌ não encontrado | Não existe no catálogo OpenRouter: nenhum id de ASR/whisper/transcribe listado entre os 469 modelos | https://openrouter.ai/api/v1/models | 2026-12-01 |
| `[STT]` alt `elevenlabs/scribe-v3-live` | ✅ confirmado | Produto real: "Scribe v3 Live" (tempo real) e "Scribe v3" (gravado), 90+ idiomas | https://elevenlabs.io/docs/capabilities/speech-to-text | 2026-12-01 |
| `[STT]` `stt_verbatim` → `assemblyai-stt-3.7` | ⚠️ diferente | ID real `assemblyai-stt-3-7` (hífen, não ponto) | https://www.assemblyai.com/docs/api-reference/transcripts/submit | 2026-12-01 |
| `[STT]` AssemblyAI `disfluencies` | ✅ confirmado | Parâmetro booleano existe e **já vem `true`** por padrão quando o modelo é `assemblyai-stt-3-7` | https://www.assemblyai.com/docs/api-reference/transcripts/submit | 2026-12-01 |
| `[STT]` AssemblyAI `format_text` | ✅ confirmado | Parâmetro booleano existe; `format_text: false` é válido (default `true`) | https://www.assemblyai.com/docs/api-reference/transcripts/submit | 2026-12-01 |
| `[STT]` AssemblyAI 0,21/hora | ✅ confirmado | `assemblyai-stt-3-7` = US$ 0,21/h (`universal-2` = 0,15/h) | https://www.assemblyai.com/pricing | 2026-12-01 |
| `[STT]` `stt_verbatim` alt `speechmatics/melia-1` | ✅ confirmado | `melia-1` existe em Batch e Realtime (além de `oak-1`, `enhanced`, `standard`; Agent STT = `linden-1`) | https://docs.speechmatics.com/speech-to-text/models | 2026-12-01 |
| `[TTS]` `tts_reference` → Cartesia `sonic-3.6` | ✅ confirmado | `sonic-3.6` GA, 44 idiomas, disponível por id contínuo ou snapshot datado | https://docs.cartesia.ai/build-with-cartesia/tts-models/latest | 2026-12-01 |
| `[TTS]` Cartesia 37–50 por 1M de caracteres | ❌ não encontrado | A página de preços só publica planos por créditos (Free, Pro 5, Startup 49, Scale 299 USD/mês); não há tarifa por 1M de caracteres — não verificável | https://cartesia.ai/pricing | 2026-12-01 |
| `[TTS]` `tts_hvpt` → ElevenLabs `v4-turbo` | ⚠️ diferente | ID real `eleven_v4_turbo` ("~100 ms"); a família tem `eleven_v4`, `eleven_v4_turbo`, `eleven_v3`, `eleven_flash_v2_5` | https://elevenlabs.io/docs/models | 2026-12-01 |
| `[CAPT]` região `brazilsouth` do Azure Speech | ✅ confirmado | `brazilsouth` é região válida do serviço de fala (tabela de regiões) | https://learn.microsoft.com/en-us/azure/ai-services/speech-service/regions | 2026-12-01 |
| `[CAPT]` Azure `EnableProsodyAssessment` | ✅ confirmado | Método de `PronunciationAssessmentConfig` no SDK (≥ 1.35.0) e campo do header `Pronunciation-Assessment` no REST | https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-pronunciation-assessment | 2026-12-01 |
| `[CAPT]` Azure `NBestPhonemes` (5) | ✅ confirmado | Até 5 phonemes alternativos por palavra, com confiança (`NBestPhonemes` / `NBest`) | https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-pronunciation-assessment | 2026-12-01 |
| `[CAPT]` prosódia só existe em `en-US` | ✅ confirmado | "Prosody assessment is only available in the en-US locale" — **atenção: o padrão do projeto é `en-GB`** | https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-pronunciation-assessment | 2026-12-01 |
| `[CAPT]` "a prosódia só existe via SDK" | ⚠️ diferente | O REST de áudio curto também aceita `EnableProsodyAssessment` no header `Pronunciation-Assessment`; SDK continua necessário para o resto (Go não suporta PA) | https://learn.microsoft.com/en-us/azure/ai-services/speech-service/rest-speech-to-text-short | 2026-12-01 |
| `[CAPT]` Azure PA 1,00/h + 0,30/h de prosódia | ❌ não encontrado | A página confirma que "Pronunciation Assessment (prosody)" é *enhanced add-on* cobrado por hora, mas os valores são renderizados por JS e a API Retail Prices não tem meter de "Pronunciation" — números não verificáveis | https://azure.microsoft.com/en-us/pricing/details/cognitive-services/speech-services/ | 2026-12-01 |
| `[CAPT]` Azure F0 = 5 h/mês grátis | ✅ confirmado | "Speech to Text … 5 audio hours free per month" no tier Free (F0) | https://azure.microsoft.com/en-us/pricing/details/cognitive-services/speech-services/ | 2026-12-01 |
| `[CAPT]` `capt_cefr` → Speechace `v9` | ❌ não encontrado | Host inacessível em 01/12/2026: `www.speechace.co` faz timeout, `api.speechace.co` devolve a página default do nginx, `/api/score/speech` = 404, `docs.speechace.com` responde vazio | https://www.speechace.co | 2026-12-01 |
| `[CAPT]` Speechace endpoint `score/speech` | ❌ não encontrado | Não verificável (mesmas tentativas acima) | https://api.speechace.co/api/score/speech | 2026-12-01 |
| `[CAPT]` Speechace campo `cefr_score` | ❌ não encontrado | Não verificável (mesmas tentativas acima) | https://docs.speechace.com | 2026-12-01 |
| `[CAPT]` Speechace Premium US$ 125/mês | ❌ não encontrado | Não verificável: página de preços inacessível a partir desta máquina | https://www.speechace.co/pricing/ | 2026-12-01 |
| `[CAPT]` alternativa funcional para cada ❌ de CAPT | ✅ confirmado | Enquanto o Speechace não for verificável, `capt_primary` (Azure PA, phoneme+IPA+prosody) cobre o eixo objetivo e `capt_local` (SpeaKoach GOP / OpenPronounce) cobre o eixo local — ambos com id e código confirmados | https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-pronunciation-assessment | 2026-12-01 |
| `[CAPT]` `capt_local` → SpeaKoach wav2vec2 + CTC + GOP | ✅ confirmado | Código existe em `speakcoach/pronunciation/` (ver linha do doador) | https://github.com/wzsyyh/SpeaKoach/blob/main/speakcoach/pronunciation/gop.py | 2026-12-01 |
| `[CAPT]` `capt_local` alt OpenPronounce | ✅ confirmado | Existe (repositório renomeado), AGPL-3.0, 261★, ativo | https://github.com/OpenPronounce/OpenPronounce | 2026-12-01 |
| `[Dados]` licença do CMUdict | ✅ confirmado | BSD-2-Clause (Carnegie Mellon University, 1993-2015) | https://github.com/cmusphinx/cmudict/blob/master/LICENSE | 2026-12-01 |
| `[Dados]` licença do `wordfreq` | ✅ confirmado | Código Apache-2.0; **os dados têm termos próprios** (ver `NOTICE.md`) — a atribuição precisa cobrir ambos | https://github.com/rspeer/wordfreq/blob/master/LICENSE.txt | 2026-12-01 |
| `[Deprecação]` `tts-1`, `tts-1-hd`, `gpt-4o-mini-tts` desligam em 06/01/2027 | ✅ confirmado | Shutdown **2027-01-06**; substituto recomendado `gpt-realtime-2.1-mini` | https://platform.openai.com/docs/deprecations | 2026-12-01 |
| `[Deprecação]` `whisper-1`, `gpt-4o-transcribe`, `gpt-4o-mini-transcribe`, `gpt-4o-transcribe-diarize` desligam em 26/02/2027 | ✅ confirmado | Shutdown **2027-02-26**; substitutos `gpt-transcribe` / `gpt-live-transcribe` | https://platform.openai.com/docs/deprecations | 2026-12-01 |
| `[Deprecação]` (extra) `/v1/audio/translations` | ✅ confirmado | Desliga em **2027-02-26** → `/v1/realtime/translations` | https://platform.openai.com/docs/deprecations | 2026-12-01 |
| `[SRS]` py-fsrs expõe `Scheduler` | ✅ confirmado | `from fsrs import Scheduler, Card, Rating, ReviewLog`; MIT; release v6.3.4 (2026-11-29) | https://github.com/open-spaced-repetition/py-fsrs | 2026-12-01 |
| `[SRS]` py-fsrs expõe `Optimizer` | ✅ confirmado | Seção "Optimizer (optional)" no README (dependência opcional) | https://github.com/open-spaced-repetition/py-fsrs#optimizer-optional | 2026-12-01 |
| `[SRS]` FSRS-6 = 21 pesos | ✅ confirmado | "`parameters` are a set of 21 model weights" | https://github.com/open-spaced-repetition/py-fsrs | 2026-12-01 |
| `[Router]` OpenRouter `session_id` | ✅ confirmado | Campo de request (máx. 256 chars) que vira a chave de *sticky routing* para maximizar cache hit | https://openrouter.ai/openapi.json | 2026-12-01 |
| `[Router]` OpenRouter `preferred_max_latency` | ✅ confirmado | Número **ou** objeto com cortes p50/p75/p90/p99, em **segundos**; é preferência, não garantia (≠ `max_price`, que bloqueia) | https://openrouter.ai/docs/features/provider-routing | 2026-12-01 |
| `[Router]` OpenRouter `require_parameters` | ✅ confirmado | Booleano, default `false`: só usa providers que suportam todos os parâmetros do request | https://openrouter.ai/docs/features/provider-routing | 2026-12-01 |
| `[Router]` OpenRouter `response_format: json_schema` | ✅ confirmado | `ChatFormatJsonSchemaConfig` no OpenAPI; `structured_outputs` presente em `claude-fable-5.2`, `gpt-6.2-astra`, `gemini-3.1-flash-lite` | https://openrouter.ai/openapi.json | 2026-12-01 |
| `[Router]` OpenRouter `service_tier` (extra) | ✅ confirmado | Enum `auto/default/fast/flex/priority/scale/ultrafast` — via de acesso ao antigo "Priority" | https://openrouter.ai/openapi.json | 2026-12-01 |
| `[Voz]` "Modo A ~750–1.000 ms" e "Modo B ~440 ms" | ❌ não encontrado | Estimativas do K2 sem fonte primária; só medição própria resolve (T3.3/T4.1 → §R4.1) | — | 2026-12-01 |
| `[Voz]` Deepgram Flux "99 ms p50 / 165 ms p95 / 5,7% WER (Coval, out/2026)" | ❌ não encontrado | Benchmark de terceiro (Coval), não publicado pela Deepgram — não verificável | https://developers.deepgram.com/docs/flux | 2026-12-01 |

### Impacto no roadmap

**1. Bloco canônico `config/providers.yaml` (§3.6) — muda.** Proposta completa em `.work/providers_proposal.yaml`. As mudanças que alteram *ids* (não só preços) são: `voice_nuance.model`, `stt_stream.model` + `alt`, `stt_verbatim.model`, `tts_hvpt.model`. As demais são preços/cache-read e uma nota de parâmetro. Exige §R3 com status `proposto` e `python scripts/roadmap_sync.py --write` + revisão humana.

**2. §2.3, §2.4 e §3.3 — a justificativa do worker "em us-east" está mal-fundamentada.** Não há região de *agent compute* na América do Sul (só `us-east`/`eu-central` documentadas); o "+235 ms" de um worker em SP é hipotético e não verificável. Ajuste: manter `us-east` por ser a região documentada mais próxima, e **remover a alegação quantitativa** (ou reescrevê-la como "estimativa a medir em §R4.1"). Afeta T3.3 e T0.2 (infra do worker).

**3. §3.6 `realtime.params` — a forma do parâmetro mudou.** `turn_detection` vive em `session.audio.input.turn_detection` (não em `session.turn_detection`) e `conversation: "none"` **não** é parâmetro de sessão: é `response.create` → `response.conversation: "none"`, para respostas *out-of-band* (classificação/diagnóstico sem poluir a conversa). Ajuste: corrigir o bloco e o critério de aceite; usar `conversation: "none"` na Trilha 3 (chamadas de diagnóstico no meio da sessão) e não no handshake. Afeta T4.1 e a ADR-009.

**4. `capt_primary` + `en-GB` — incompatibilidade dura.** A prosódia do Azure PA existe **só em `en-US`**, e o padrão canônico do projeto é `en-GB` (AGENTS.md, §3.5). Ou a rubrica de prosódia (`prosody_lt`, `prosody_gte` em `review_rubric.yaml`) fica indisponível para `en-GB`, ou a avaliação de prosódia passa a exigir um segundo passe `en-US`. Ajuste proposto: §R3 nova decisão — `capt_primary.language = en-US` **apenas** para o eixo prosódia (accuracy/fluency seguem no locale do plano) e a rubrica cai para `fallback_without_capt` quando `prosody` for `null`. Afeta T5.1, T5.2, T6.2, T4.3.

**5. "Prosódia só via SDK" deixa de ser verdade.** O REST de áudio curto aceita `EnableProsodyAssessment`. Isso simplifica a T5.1 (dá para fazer o primeiro corte sem o SDK) mas **não** elimina o SDK: o Go não suporta PA e o SDK continua a ser o caminho para streaming e para `NBestPhonemes` com timing. Ajuste: T5.1 começa por REST (mais simples de testar) e o SDK entra como otimização.

**6. T5.2 (Speechace) fica bloqueada.** Nenhuma premissa do Speechace é verificável hoje (host inacessível). Ajuste: manter `capt_cefr.flag: ultra` e `capt_cefr: false` nos perfis lite/elite, **não** gastar a T5.2 antes de (a) obter conta ou (b) confirmar a doc por outro caminho; registrar em §R3 como "pendente de verificação", não como aprovado.

**7. T4.2 (verbatim) — id e defaults.** Trocar `assemblyai-stt-3.7` por `assemblyai-stt-3-7`; `disfluencies` já é `true` por default nesse modelo (enviar explícito mesmo assim, para não depender do default) e `format_text: false` é válido. O preço 0,21/h está correto. A alternativa `universal-3.6-pro` não existe → usar `speechmatics/melia-1` (verificada).

**8. T2.1 (`llm_router` + perfis).** Três correções de contrato: (a) `session_sticky` é realizado pelo campo de request `session_id` do OpenRouter — o router deve gerar um id por sessão e reusá-lo; (b) `preferred_max_latency` é objeto de percentis **em segundos** e é só preferência; (c) os `cache_read` de `voice_openai` e `diagnostic_frontier` estavam 2× acima do real, o que inflava a estimativa de custo do T2.3. `service_tier` existe e é a via para o antigo "Priority" do Gemini.

**9. T3.2 / T8.1 (FSRS).** py-fsrs v6.3.4 entrega `Scheduler` **e** `Optimizer` (opcional) com 21 pesos (FSRS-6) — as premissas estão corretas. Recomendo pin `fsrs>=6.3,<7` e `optimizer` como extra opcional, para o T8.1 não quebrar por major nova.

**10. T0.2 (fork + subir o app).** O `docker-compose.yml` do upstream **puxa imagens do ghcr** em vez de construir; num fork isso significa ou usar as imagens oficiais (rápido, mas não testa o nosso código) ou adicionar `build:` no `docker-compose.override.yml`. Isso precisa entrar em §R2/§R6 e muda o critério "`docker compose up -d` sobe frontend, backend, Postgres e Redis" (hoje ele sobe, mas com código de terceiros).

**11. §2.1 / ADR-002 (rota MIT).** A afirmação "`ts-fsrs` v6 (FSRS-7, otimizador Rust/WASM)" no openlingo é **falsa**: não há `ts-fsrs`, o SRS é SM-2, e o repo está sem releases e sem commits desde 2026-05-15. A rota MIT fica mais caras do que o ROADMAP sugere (FSRS inteiro a implementar + stack TS/Bun/Drizzle sem o ecossistema Python). Ajuste: reescrever a frase e reclassificar a ADR-002 como "rota de licença, custo maior".

**12. §2.5 (perfis de orçamento) e §R4.** Os preços mudam a conta: `voice_fast` fica ~44% mais barato; `voice_nuance` com `claude-sonnet-5.5` fica ~33% mais barato que `4.6`; `stt_stream` cai para 0,0065/min. Recomendo recalcular o teto (`monthly_cap_usd: 100`) **depois** de T2.3 existir, e não por estimativa. O `fx` de 5,57 está ok (PTAX 5,5686).

**13. §R3 — novas linhas propostas (status `proposto`).** ADR-015 `voice_nuance` = `claude-sonnet-5.5` (4.6 como alt); ADR-016 `stt_stream` = `flux-general-en`; ADR-017 prosódia `en-US` como passe separado (§ item 4); ADR-018 `service_tier`/`session_id` como mecanismo do `session_sticky`; ADR-010 confirmada (embeddings 1536 ✓).

**14. §2.2 — link do OpenPronounce** deve apontar para `https://github.com/OpenPronounce/OpenPronounce` (o caminho `Halleck45/...` redireciona, mas o texto do ROADMAP fica errado).

### Config sugerida

Ids que existem **hoje** (01/12/2026), com o preço verificado. Este é o mesmo conteúdo de `.work/providers_proposal.yaml`.

```yaml
fx_brl_per_usd: 5.57           # PTAX venda 5,5686 em 01/12/2026 (BCB); 5,57 continua válido
profiles:
  voice_fast:
    provider: openrouter
    model: google/gemini-3.1-flash-lite          # existe; US$ 0,25 in / 1,50 out
    alt: [anthropic/claude-haiku-5.5]            # existe; US$ 0,10 in / 0,50 out — mais barato que o primário
    params: {provider: {preferred_max_latency: {p90: 1.2}}, session_sticky: true}   # latência em SEGUNDOS; sticky = campo session_id
    cost_usd_per_1m: {in: 0.25, out: 1.50, cache_read: 0.025}
  voice_nuance:
    provider: openrouter
    model: anthropic/claude-sonnet-5.5           # existe; US$ 2,00 / 10,00 / 0,10 — mais novo e mais barato que 4.6
    alt: [anthropic/claude-sonnet-4.6]           # existe; US$ 3,00 / 15,00 / 0,30
    params: {provider: {preferred_max_latency: {p90: 1.2}}, session_sticky: true}
    cost_usd_per_1m: {in: 2.00, out: 10.00, cache_read: 0.10}
    flag: elite
  voice_openai:
    provider: openai
    model: gpt-6.2-sol                           # existe; standard 2,00/10,00; Fast mode 4,00/20,00 (Priority→Fast em 30/07/2026)
    cost_usd_per_1m: {in: 2.00, out: 10.00, cache_read: 0.10}
  diagnostic_frontier:
    provider: openrouter
    model: anthropic/claude-fable-5.2            # existe; US$ 8,00 / 40,00 / 0,20
    alt: [openai/gpt-6.2-astra, anthropic/claude-opus-5.5]   # 8,00/40,00/0,40 · 4,00/20,00/0,20
    params: {response_format: json_schema, provider: {require_parameters: true}}
    cost_usd_per_1m: {in: 8.00, out: 40.00, cache_read: 0.20}
  realtime:
    provider: openai
    model: gpt-realtime-2.1                      # existe; áudio 32,00/64,00/0,40 por 1M
    params: {turn_detection: {type: semantic_vad, eagerness: auto}}   # caminho real: session.audio.input.turn_detection
    cost_usd_per_1m_audio: {in: 32.00, out: 64.00}
    flag: elite
  embeddings:
    provider: openai
    model: text-embedding-3-small                # existe; 1536 dims
  stt_stream:
    provider: deepgram
    model: flux-general-en                       # id real; 0,0065/min
    alt: [elevenlabs/scribe-v3-live, speechmatics/melia-1, deepgram/nova-3]
    cost_usd_per_min: 0.0065
  stt_verbatim:
    provider: assemblyai
    model: assemblyai-stt-3-7                    # id real (hífen); 0,21/h
    params: {disfluencies: true, format_text: false}   # disfluencies já é default true neste modelo
    alt: [speechmatics/melia-1]
    cost_usd_per_hour: 0.21
  tts_reference:
    provider: cartesia
    model: sonic-3.6                             # existe (GA, 44 idiomas)
    params: {speeds: [0.75, 1.0, 1.15]}
    alt: [elevenlabs/eleven_v4_turbo]
    cost_usd_per_1m_chars: [37, 50]              # NÃO publicado pelo provedor (planos por crédito) — estimativa a medir em §R4
  tts_hvpt:
    provider: elevenlabs
    model: eleven_v4_turbo                        # id real (~100 ms)
    params: {min_voices: 4, accents: [us, uk, au, in]}
  capt_primary:
    provider: azure-speech
    region: brazilsouth
    params: {granularity: phoneme, phoneme_alphabet: IPA, prosody: true, miscue: true, nbest_phonemes: 5, prosody_locale: en-US}
    cost_usd_per_hour: {base: 1.00, prosody: 0.30}   # estrutura confirmada; valores não verificáveis
    free_hours_per_month: 5
  capt_cefr:
    provider: speechace
    model: v9
    params: {include_fluency: 1, include_intonation: 1}
    cost_usd_per_month: 125
    flag: ultra
  capt_local:
    provider: local
    model: speakoach-wav2vec2-ctc-gop             # código existe em speakcoach/pronunciation/
    alt: [openpronounce]
    flag: capt_local
  lexicon:
    provider: local
    model: cmudict+wordfreq                       # BSD-2-Clause + Apache-2.0 (dados com NOTICE próprio)
    alt: [diagnostic_frontier]
forbidden_models: [tts-1, tts-1-hd, gpt-4o-mini-tts, whisper-1, gpt-4o-transcribe, gpt-4o-mini-transcribe, gpt-4o-transcribe-diarize]
# desligamentos confirmados: 06/01/2027 (TTS) e 26/02/2027 (STT); substitutos gpt-realtime-2.1-mini, gpt-transcribe, gpt-live-transcribe
```

### Decisão sobre a base

**Confirma-se `artcc/freelingo` como base.** Não recomendo a rota MIT.

**A favor do FreeLingo (verificado):** o backend é Python 3.14/FastAPI — a mesma linguagem de Pipecat, py-fsrs 6.3.4, Azure Speech SDK e do CAPT do SpeaKoach, então nenhum runtime é duplicado; o app já entrega exatamente os contratos que o ROADMAP assume: AGPL-3.0, Next.js 16.4.6 + React 19.3.1, PostgreSQL 16 e Redis 7 em Compose, `/ws/conversation`, **50** situações de fala (o "50 role-plays" é literal), SM-2 isolado em `flashcard_sm2.py` (ponto de troca por FSRS-6) e refresh JWT em Redis. E está vivo: v1.14.25 em 2026-11-28, 86 forks, zero issues abertas.

**Contra o openlingo (verificado):** MIT, mas o SRS é **SM-2**, não `ts-fsrs` (a premissa do ROADMAP está errada), não há releases, o último commit é de 2026-05-15 e o repo está em plena refatoração (`refactor_rust/`, `refactor_cloudflare/`) — adotá-lo agora significa herdar um alvo em movimento e reimplementar FSRS em TS. Além disso, a stack TS/Bun/Drizzle obrigaria o microserviço Python de voz a virar um segundo deploy desde o dia 1, contra o princípio "fork com costuras mínimas".

**Ressalva honesta:** a AGPL-3.0 é adequada para uso pessoal e self-host, mas fecha a porta a um produto de código fechado — exatamente o gatilho da ADR-002. Se houver intenção comercial, a decisão muda de base, não de arquitetura; e nesse cenário o custo real é maior do que o ROADMAP estima (FSRS + stack TS + repo instável).

**Duas ressalvas operacionais que a decisão não resolve:** (a) o `docker-compose.yml` do upstream usa imagens do ghcr, então o fork precisa de um `override` com `build:` para testar código próprio (T0.2); (b) a prosódia do Azure só existe em `en-US` e o padrão do projeto é `en-GB` — é a pendência mais séria em aberto para a Trilha 2.
<!-- END:R1 -->

## R2. Mapa do código real (FreeLingo + nosso)

*Responsável: T0.2, atualizada por quem mexer nos pontos de costura. Prevalece sobre a §3 em nomes de pastas e convenções.*

<!-- BEGIN:R2 -->
**Estrutura real e mapeamento para a §3.2:** *(T0.2, 01/12/2026)*

| Upstream (real) | §3.2 (alvo) | Observação |
| :-- | :-- | :-- |
| `backend/app/{core,models,routers,schemas,services,utils,data,templates}` | mantido intacto | 34 routers, 40+ services, 23 models |
| — | `backend/app/ext/` | nosso código, montado por 1 chamada em `main.py` |
| `frontend/src/{app,components,lib,store,hooks,i18n,data,types}` | mantido intacto | Next.js 16 App Router |
| — | `frontend/src/features/` | nossas features, 1 pasta por domínio |
| `backend/alembic/versions` (63 revisões upstream, head `0063_weekly_voice_default.py`; cadeia `ep_*` até `0065_ep_provider_credentials.py`) | migrações `ep_*` encadeadas no head | ADR-007 |
| `docker-compose.yml`, `docker-compose.dev.yml` | + `docker-compose.override.yml` | pgvector, minio, workers, voice-engine, caddy |
| `backend/tests` (~120 arquivos, pytest + `asyncio_mode=auto`, cobertura mínima 70%) | + `backend/tests_ext` | suíte offline da extensão |
| `specs/*.instructions.md`, `docs/`, `AGENTS.md`, `README.md` | não são fonte de verdade (§0.1) | allowlist do `roadmap_sync` |
| `frontend` (vitest + Playwright) | + vitest por feature | testes de componente e E2E |

**Pontos de chamada de IA e fluxo `/ws/conversation`:** *(T0.2)*

- WebSocket: `backend/app/routers/conversation.py:214` (`@router.websocket("/ws/conversation")`); aceita a conexão, autentica pelo primeiro JSON, resolve estudo/idioma e delega ao pipeline (`:680`).
- Pipeline: `backend/app/services/conversation_pipeline.py:76` (`class ConversationPipeline`) — STT → LLM → TTS com *barge-in*, retry de TTS (`:43`) e timeout de sessão.
- LLM: `backend/app/services/llm_adapter.py` (`LLMTool`, `LLMToolCall`, `LLMStream`, `LLMToolResultEvent`); provedores `ollama|openai|anthropic|deepseek` em `app/core/config.py`. Nossa extensão **não** usa esse adaptador: usa `packages/llm_router` (ADR-003).
- STT/TTS do upstream: `app/services/stt_service.py` (Whisper local/OpenAI), `app/services/tts_service.py` (Kokoro/OpenAI) e `gemini_tts_service.py`. Nossos `app.ext.tts` e `app.ext.verbatim` são independentes e ficam atrás de config.
- Redis: `app/core/deps.py:20` (`get_redis`) — tokens de refresh, manutenção e rate limit. Não existe fila de jobs genérica: a Trilha 2/3 usa Redis Streams (`app.ext.events`, ADR-004).

**SM-2, flashcards, modelos de dados, usuários (tipo da PK), Alembic, filas, autenticação:** *(T0.2)*

- SM-2: `backend/app/services/flashcard_sm2.py` (`sm2_update`), modelo `app/models/flashcard.py`, fluxo `app/services/review_service.py`. Nossos cards falados vivem em `ep.spoken_cards` com FSRS-6 (`app.ext.srs`), não tocam nesses arquivos (ADR-005).
- **PK de usuário: `Integer` autoincrement** (`backend/app/models/user.py:15`), não `uuid` → `ep.user_id` é `integer` em todas as tabelas e as FKs para `users.id` entram na migração `ep_*` (ADR-014).
- Autenticação: JWT HS256 (`app/core/security.py:27` `create_access_token(user_id: int, role: str)`) com *access* curto e *refresh* rotativo em Redis; `app/core/deps.py` resolve o usuário.
- Migrações: `backend/alembic/versions` (63 revisões upstream; head `0063_weekly_voice_default.py`), com a cadeia `ep_*` a ir até `0065_ep_provider_credentials.py` (17 tabelas do schema `ep`).
- Testes: backend `pytest` (`backend/tests`, SQLite em memória, `SECRET_KEY` de teste); frontend `vitest`; E2E Playwright.

**Pontos de costura (`arquivo:linha`):** *(T0.2)*

- `backend/app/main.py:26-57` (imports de routers) e `:157-189` (inclusão) → **uma** chamada `mount_ext(app)` logo após `:189`.
- `backend/app/routers/conversation.py:214` → a T3.3 enriquece o contexto do turno (prefixo + cauda) sem alterar o resto do router.
- `backend/app/services/flashcard_sm2.py` → a T3.2 documenta a migração/desativação para os nossos cards; o SM-2 do upstream continua servindo os flashcards dele.
- `backend/app/core/database.py:5` (engine do upstream) → a extensão usa o próprio engine (`app.ext.db.session`) para isolar o schema `ep`; ambos apontam para o mesmo banco.
- `frontend/src/app/(app)/**` → cada feature nova adiciona uma rota que importa de `frontend/src/features/<feature>`.

**Allowlist de `.md` do upstream (para o `roadmap_sync`):** *(T0.2)*

A lista vive em `.github/md-allowlist.txt` (58 entradas, uma por linha) e cobre: os 55 `.md` do upstream, `ROADMAP.md`, `SECURITY.md` e `CLAUDE.md`. O `--check` falha se aparecer qualquer outro `.md` versionado. O contrato de governança dos agentes vive em `CLAUDE.md` (espelhado por `AGENTS.md`, que é do upstream e não foi alterado).

**Divergências em relação à §3:** *(T0.2)*

1. **`user_id` é `integer`, não `uuid`** (ADR-014) — a PK de `users` é `Integer` autoincrement.
2. **Python 3.14** no upstream (aqui: 3.12 no desenvolvimento local, 3.14 no CI/imagem). O código de `app/ext` é compatível com 3.12+.
3. **Frontend**: as features ficam em `frontend/src/features/` e as rotas em `frontend/src/app/(app)/`; não existe a pasta `frontend/src/features` no upstream (é criação nossa).
4. **Sem Docker/PostgreSQL/Redis nesta máquina Windows**: a suíte `backend/tests_ext` roda em SQLite com o schema `ep` anexado (`app.ext.db.session`), eventos em memória. PostgreSQL 16 + pgvector e Redis 7 são validados na CI e no deploy (§R6).
5. **O tutor do upstream chama-se "Capi"**; os prompts canônicos do Apêndice A chamam "Coach" e só valem para as sessões criadas por `app.ext` (não substituem o tutor do upstream).
6. **Upstream já tem TTS/STT próprios** (Kokoro/OpenAI/Gemini e Whisper/OpenAI). Os nossos provedores (`app.ext.tts`, `app.ext.verbatim`, `app.ext.capt`) são independentes e controlados por `config/providers.yaml`.
7. **Repositório público** (ADR-017), embora a §2.1 fale em repo privado: a AGPL-3.0 do upstream permite, não há segredos no histórico e o Scorecard/rulesets só existem em repo público no plano gratuito.
8. **`specs/` descreve o upstream**, não este fork: é evidência de comportamento, não contrato nosso (§0.1).
<!-- END:R2 -->

## R3. Decisões (ADRs)

*Mudança de contrato exige nova linha aqui. Status: proposto → aceito/revisado/rejeitado.*

<!-- BEGIN:R3 -->
| ID | Decisão | Status | Contexto e consequência |
| :-- | :-- | :-- | :-- |
| ADR-001 | A base é um fork do `artcc/freelingo` (AGPL-3.0, uso pessoal) | proposto (confirmar após R1/R2) | O backend Python acopla direto com Pipecat, py-fsrs, Azure SDK e SpeaKoach (§2.1). |
| ADR-002 | Rota MIT (`pretzelai/openlingo` + microserviço Python) só se houver intenção comercial em código fechado | proposto | Todas as ondas continuam válidas; muda só a camada web (§2.1, K2 §5). |
| ADR-003 | Dual-Key: OpenRouter só para LLM de texto e raciocínio; OpenAI direta para Realtime; STT, TTS e CAPT direto nos especialistas | proposto | O OpenRouter não roteia Realtime S2S e tem restrições nos endpoints de áudio (K2 §5, armadilha 2). |
| ADR-004 | Três trilhas desacopladas por eventos em Redis Streams (`ep:*`), reaproveitando a fila do upstream se houver equivalente | proposto | A auditoria nunca entra no caminho crítico da voz (§3.1, §3.7). |
| ADR-005 | O FSRS do app é a fonte da verdade do agendamento; o Anki é espelho; revisões do Anki entram como logs `anki_mobile` | proposto | Evita agendamento duplo e conflitante (T7.3). |
| ADR-006 | Áudio: WAV PCM16 16 kHz mono para auditoria, MP3 para Anki/iOS, MinIO, retenção de 90 dias para brutos | proposto | Formatos aceitos por AssemblyAI e Azure; compatível com AnkiWeb e iOS (§3.9). |
| ADR-007 | Schema `ep` isolado no Postgres do upstream; migrações `ep_*` só pela T2.2; teste compara o schema migrado com §3.5 | proposto | Merges do upstream ficam baratos; nada de *alembic heads* paralelos (§6.3). |
| ADR-008 | Fonte única: `ROADMAP.md` + `roadmap_sync`; nenhum outro `.md` nosso; markdowns do upstream intocados e fora da fonte de verdade | **aceito** (pedido do usuário em 01/12/2026) | Relatórios incorporados na Parte III e removidos; CI bloqueia `.md` novos (§0.1, §3.8). |
| ADR-009 | O Modo B (`gpt-realtime-2.1`) roda no voice-engine (*server-side*), não no navegador | proposto | Mesma bifurcação de áudio dos dois modos; a chave nunca chega ao navegador; o salto SP↔EUA já está nos ~440 ms do K2 §2.5. |
| ADR-010 | Embeddings com `text-embedding-3-small` (1536 dims) para `error_nodes` | proposto (confirmar em R1) | Alinha com o `vector(1536)` do K2 §3.1. |
| ADR-011 | Banco de palavras com FSRS-6 **preset `words`** (parâmetros e logs próprios em `ep.word_review_logs`), separado dos cards falados | proposto | Reconhecer uma palavra tem dinâmica de memória diferente de produzir uma frase; o otimizador (T8.1) calibra cada preset. |
| ADR-012 | Falar a palavra no minigame é upgrade opcional (T6.5) e **não** altera o FSRS até a precisão por palavra chegar a ≥ 0,80 no golden set | proposto | Avaliar uma palavra isolada é o caso menos confiável (Azure por palavra r = 0,62; gráfico K1-2). |
| ADR-014 | `ep.user_id` é `integer` em todas as 12 tabelas que o carregam, e as FKs para `users.id` entram na migração `ep_*` | **aceito** (T0.2/§R2, 01/12/2026) | A PK de `users` do FreeLingo é `Integer` autoincrement (`backend/app/models/user.py:15`), não `uuid`. Manter `uuid` exigiria um mapa de identidade paralelo e quebraria joins e FKs; o §3.5 já previa este ajuste. |
| ADR-013 | O bloco canônico `providers.yaml` passa a refletir os ids e preços verificados na §R1 (T0.1) | **aceito** (01/12/2026) | `voice_nuance` → `claude-sonnet-5.5` (mais novo e ~33% mais barato que 4.6), `stt_stream` → `flux-general-en`, `stt_verbatim` → `assemblyai-stt-3-7`, `tts_hvpt` → `eleven_v4_turbo`, preços de `voice_fast` (−44%), cache-read de `voice_openai`/`diagnostic_frontier` pela metade. `preferred_max_latency` é em segundos e é preferência; `session_sticky` é realizado pelo campo `session_id`; `conversation: "none"` pertence a `response.create` (out-of-band), não ao handshake. |
| ADR-016 | O SM-2 fica restrito aos `flashcards` do upstream e **não** é migrado: todo card de `ep.spoken_cards` é agendado só por FSRS-6 | **aceito** (T3.2, 01/12/2026) | O `flashcards` do upstream guarda quatro contadores SM-2 e nenhum log por revisão: os pares (nota, instante) que o FSRS e o otimizador da T8.1 precisam não existem, e qualquer conversão inventaria avaliações. `next_review` é `date`, não instante UTC, e o card upstream é item de vocabulário, não card falado. O SM-2 continua servindo o vocabulário do FreeLingo; os dois agendadores nunca se cruzam (ADR-011 separa o preset `words`). |
| ADR-017 | O repositório é **público** (AGPL-3.0), embora a §2.1 fale em repo privado | **aceito** (01/12/2026) | A licença do upstream permite; não há segredo no histórico (gitleaks no CI); rulesets, Scorecard e push protection do plano gratuito só existem em repo público. Uso pessoal continua possível por self-host. |
| ADR-018 | O bloco "merge, nunca rebase" da skill de governança é anexado ao `AGENTS.md` do upstream (append, sem reescrever o conteúdo existente) | **aceito** (01/12/2026) | É o único mecanismo que faz a política chegar a qualquer agente sem depender da skill instalada; o bloco é delimitado (`oss:merge-policy`) e o resto do arquivo fica intocado. Exceção explícita à §0.1. |
| ADR-019 | A prosódia do Azure PA roda num passe **`en-US`** separado, porque só existe nesse locale; accuracy/fluency seguem no locale do plano | **aceito** (T0.1, 01/12/2026) | A §R1 confirmou que a prosódia é en-US-only e que o padrão do projeto é `en-GB`. Sem isso a rubrica `prosody_*` ficaria sempre nula. A T5.1 faz os dois passes e a rubrica cai em `fallback_without_capt` quando a prosódia não existir. |
| ADR-020 | `capt_cefr` (Speechace) fica **pendente de verificação** e desligado em lite/elite | **proposto** (T0.1, 01/12/2026) | Nenhuma premissa do Speechace foi verificável em 01/12/2026 (host inacessível, doc vazia, endpoint 404). A T5.2 não começa antes de haver conta ou documentação confirmada; `ultra` continua com a flag e a T5.1 cobre o eixo objetivo. |
| ADR-015 | Os dados pedagógicos, rubricas e prompts canônicos ficam versionados em `content/` e `config/` gerados pelo `roadmap_sync`; a allowlist de `.md` vive em `.github/md-allowlist.txt` e é espelhada na §R2 | **aceito** (T1.1, 01/12/2026) | O `--check` precisa de uma fonte de verdade legível por máquina para a regra "nenhum `.md` nosso" (§3.8); o arquivo é a única extensão permitida desse contrato. |
| ADR-021 | A busca híbrida do grafo de erros usa fusão RRF com pesos em `flags.yaml` (`search.vector_weight` 0,7 · `fts_weight` 0,3 · `rrf_k` 60) e `hnsw.iterative_scan = relaxed_order` nas consultas filtradas | **aceito** (T2.2, 01/12/2026) | Pesos no código seriam um contrato escondido; o bloco canônico permite calibrar sem deploy. `iterative_scan` exige pgvector ≥ 0.8 e é ignorado silenciosamente em versões antigas. |
| ADR-022 | O trigger append-only dos logs aceita uma escotilha explícita `SET LOCAL ep.append_only_maintenance = 'on'` que permite DELETE (nunca UPDATE), para a purga de conta da T9.2 | **aceito** (T2.2, 01/12/2026) | Sem a escotilha, apagar um usuário no upstream falha por FK + trigger. A escotilha é por transação, não global, e não permite reescrever histórico. |
| ADR-023 | Os payloads de evento declaram o **mínimo** obrigatório; campos adicionais são permitidos e não versionam o evento | **aceito** (01/12/2026) | `session.ended` passou a levar também `ended_at`, `reason`, `persona`, `scenario`, `engine`, `profile` e `prefix_sha256` (T3.1/T3.3) sem quebrar nenhum consumidor: os handlers leem chaves, não posições. Mudar o mínimo continua exigindo §R3 + edição do bloco de `events.yaml`. |
| ADR-024 | O Modo B roda na ponte WebSocket **server-side** e a telemetria dele usa um canal *out-of-band* (`conversation: "none"`, uma resposta de cada vez) que nunca entra no histórico; a transcrição do Realtime é só de exibição e a evidência continua a ser o verbatim da T4.2 | **aceito** (T4.1, 01/12/2026) | A chave fica no worker (ADR-009) e o diagnóstico não pode contaminar o diálogo; a atribuição de uma resposta *out-of-band* exige uma chamada em voo por vez. Sem chave ou com perfil que não liga `realtime`, a sessão cai para a cascata com motivo; falha de *handshake* com chave encerra a sessão em vez de degradar em silêncio. `response.audio.*` e `response.output_audio.*` são ambas aceitas porque a API renomeou os eventos. |
| ADR-025 | Só cards ligados a um `error_nodes` viram alvos escondidos; o detector pós-turno usa `voice_fast`, marca a evidência do diálogo como `low_confidence` e passa a usar o verbatim quando ele existir, com no máximo uma revisão `spontaneous_live` por alvo por sessão | **aceito** (T4.5, 01/12/2026) | O bloco `[HIDDEN_TARGETS]` renderiza a coordenada `(taxonomy, pattern_key)` do nó; um card sem nó apontaria para o erro errado. Uma chamada por turno no `diagnostic_frontier` custaria ~US$ 0,25 por sessão de 20 turnos contra ~US$ 0,008 com `voice_fast`. O texto do diálogo não preserva disfluências, por isso o veredito não pode valer o mesmo que o do verbatim. Repetir o alvo na mesma conversa não gera revisões novas. |
| ADR-026 | A fila de revisão lê o orçamento de novas de `flags.yaml['srs'].new_cards_per_day`; o ajuste manual grava uma segunda linha append-only em `spoken_review_logs` com `is_override`, sem áudio e sem chamar o modelo | **aceito** (T4.3, 01/12/2026) | O limite já é canônico na §3.6 e o código não pode repeti-lo. O override preserva a revisão original e a sugestão da rubrica, e o `done_today` conta cards distintos para um override não contar duas vezes. A rota filtra cards `proposed` até a T3.2 corrigir `REVIEWABLE_STATUSES`. |
| ADR-027 | A **ponte SSE entre processos** é um consumidor do grupo `sse_bridge` instalado no lifespan do backend (seam `app.ext.api.mount_ext`) que lê `utterance.verbatim_ready`, `utterance.capt_ready` e `insights.ready` do Redis Streams e os entrega ao fan-out local por `EventBus.dispatch` (sem republicar, com dedupe por `(evento, id)` e uma task por evento); só com `EP_EVENT_TRANSPORT=redis_streams`; com transporte em memória não há ponte | **aceito** (issue #17, PR #32, 05/12/2026) | `EventBus.subscribe` é in-process e os workers rodam noutro contentor: sem a ponte a tela de sessão não recebia eventos em produção. O `dispatch` evita um segundo write/retry/efeito no ledger — o evento foi lido, não produzido. O SSE mantém filtro por sessão, heartbeat e enrichment. Limitação assumida: **uma réplica** de backend (um consumer group distribui as mensagens entre consumidores); fan-out multi-réplica exigiria grupo por réplica ou pub/sub. Não exercitado com Redis real nesta máquina (testes com backend falso). |
| ADR-028 | O CAPT primário usa o **REST de áudio curto** do Azure Pronunciation Assessment (header `Pronunciation-Assessment` em base64, segmentação a 30 s, dois passes de locale: en-GB para accuracy/fluency e en-US para prosódia) e o adaptador SDK é opcional, atrás de *lazy import* | **aceito** (T5.1, 01/12/2026) | A §R1 corrigiu a premissa "prosódia só via SDK": o REST aceita o header. O caminho REST é testável sem o pacote `azure-cognitiveservices-speech` e o SDK continua disponível por configuração. A prosódia só existe em en-US (ADR-019), por isso o segundo passe é *best-effort*: falhou, `prosody=null` e a rubrica cai em `fallback_without_capt`. |
| ADR-029 | O Speechace fica atrás do perfil `ultra` com teto mensal e **não** entra em lite/elite; o ledger grava `units_15s` com `cost_usd=0` (plano fixo) e o comparativo da §R4.4 só o mantém se ganhar ≥10 p.p. de deteção sobre o Azure | **proposto** (T5.2, 01/12/2026) | O *shape* do payload e a doc seguem inverificáveis (ADR-020): o normalizador usa acessores tolerantes e nunca inventa valor. O plano fixo de US$ 125/mês é inverificável e só se justifica se pagar o eixo objetivo; nenhuma chamada paga sai sem o gate do perfil e do teto. |
| ADR-030 | O `audit_tracker` é o **único produtor** de `session.audit_complete`: consome só `session.ended`, lê as linhas commitadas de `ep.utterances`/`ep.voice_sessions`, espera o verbatim (+ `azure_capt_json` quando `capt_primary` está ligado) até `EP_SESSION_AUDIT_TIMEOUT_S` (90 s contados de `ended_at`) e grava `audit_status` (`complete`/`partial`/`timeout`) com transição atómica antes de publicar | **aceito** (T6.4b, 01/12/2026) | O banco é a fonte de verdade: eventos de prontidão perdidos custam latência, nunca correção. `partial`/`timeout` também publicam — a v2 sintetiza o que existe e o status fica no log. O SSE vê os eventos de outro processo pela ponte da ADR-027 (`sse_bridge` + `EventBus.dispatch`). |
| ADR-031 | O Estúdio de Takes **não** ganha tabela `ep.takes`: áudio em `takes/{card}/{take}.wav` e *sidecars* JSON (`takes/{card}/{take}.json` e `takes/{card}/index.json`) no object store, seguindo os padrões da T3.4/T4.3 | **aceito** (T6.1, 01/12/2026) | A §3.5 é canónica e uma tabela nova exigiria migração `ep_*` fora da matriz da tarefa. O histórico consultável é o índice JSON; relatórios que precisem de SQL por fonema ficam como extensão futura (a proposta de `ep.takes` fica registada, não implementada). |
| ADR-032 | Os factos derivados da rubrica (`long_midclause_pause`, `anomalous_pauses`, `critical_pb_interference`) são definidos em código (`grading/rubric.py`) e a tabela CAPT só se aplica quando accuracy **e** prosódia foram medidas; caso contrário aplica-se `fallback_without_capt` com o motivo registado | **aceito** (T6.2, 01/12/2026) | O bloco canónico §3.6 nomeia os factos, não as definições; movê-las para o YAML criaria uma segunda gramática. A prosódia é en-US-only (ADR-019), logo o caminho sem os dois eixos é estrutural — a nota de accuracy nunca é usada como se fosse a tabela completa. |
| ADR-033 | A pronúncia do sintetizador v2 é **verbalização de medição**: todo `pronunciation_finding` copia palavra, IPA esperado, IPA ouvido, taxonomia e score de um desvio medido no `acoustic_evidence` do utterance citado e nomeia o engine; o validador descarta qualquer outro achado | **aceito** (T6.3, 01/12/2026) | Materializa P3 no código em vez de confiar no prompt (o modelo multimodal inventa diagnóstico de pronúncia sem âncora). `error_patterns` acústicos também exigem `pattern_key` canónica e desvio medido no turno; card fonético exige `target_ipa` e atividade `minimal_pairs`/`shadowing` ligada. |
| ADR-034 | O CAPT local é um **serviço opcional, OFF por omissão** (`capt_local: false` nos três perfis), processo separado em `services/capt-local/`, com o alinhador CTC+GOP transplantado do SpeaKoach (MIT) e evidência no schema canónico (`engine:"local"`, sem prosódia nem taxonomia) | **aceito** (T6.4, 01/12/2026) | Pesos (wav2vec2 ~1,2 GB), torch e espeak-ng (GPLv3+) não podem ser embarcados na imagem principal sem decisão de licença do 👤; a costura backend→serviço também fica para o deployment (`EP_CAPT_LOCAL_URL` + fallback). Atribuição MIT no bloco [14] do `THIRD_PARTY_NOTICES.txt`. |
| ADR-035 | A etapa de pronúncia da palavra no minigame é **indicativa**: veredito ≥60 e IPA não alteram o FSRS (`affects_rating: false`) e a escrita está desligada por código (`RATING_WRITE_ENABLED=False`) mesmo com a config ligada | **aceito** (T6.5, 01/12/2026) | A ADR-012 continua proposto: ligar exige `eval/eval_word_pron.py --live` com precisão por palavra ≥0,80 em ≥30 amostras, o número na §R4.7 e nova decisão em §R3. O `rt_ms` da etapa também não entra nas estatísticas do jogo nem no ranking. |
| ADR-036 | A importação de revisões do Anki conta cada revisão **uma vez**: só revisões posteriores à última registada, só *revlog* `type` 0/1/2 com `ease` 1–4, só o deck espelho (nunca o de mineração) | **aceito** (T7.3, 01/12/2026) | Implementa a ADR-005 sem dupla contagem: o app continua a fonte do agendamento e as revisões mobile são factos reais da memória do aluno. O *revlog* viaja em `semantic_json` (a tabela não tem coluna de proveniência) e a dedupe usa o instante epoch-ms. |
| ADR-037 | O sintetizador mantém **duas versões coexistentes**: v1 (`session.ended`, grupo `insights`, só texto) e v2 (`session.audit_complete`, grupo `insights_v2`, verbatim + acústica + mastery), com linhas `(session_id, version)` e `insights.ready` chaveado `session_id:version`; o prompt v2 é A.3 + `MULTIMODAL_ADDENDUM` em código até à revisão humana do Apêndice A.3 | **aceito** (T6.3, 01/12/2026) | A v2 depende do CAPT assíncrono e não pode atrasar o fim da sessão; a v1 fica para rollback e para sessões sem áudio auditado. Mudar o bloco canónico do prompt exige revisão humana + `roadmap_sync --write` (daí o addendum); `flags.insights.version` continua 1 até essa revisão. |
| ADR-038 | `ep.error_nodes.ewma_mastery` move-se **nos dois sentidos** por revisões e uso espontâneo (pesos: `spontaneous_live` 1,0 · drill/shadowing 0,8 · anki 0,6), aplicado na síntese v2 sobre as revisões posteriores ao último `ep.session_insights.created_at` do aluno; "dominado" usa `reinjection.mastered_threshold` com `>` | **aceito** (T6.3, 01/12/2026) | Sem movimento descendente o nó nunca sai da reinjeção e o tutor cobra para sempre o que já foi aprendido. O watermark usa `session_insights.created_at` (sem schema novo); duas sínteses v2 concorrentes do mesmo aluno podem ler o mesmo watermark — mitigação futura com lock por `user_id`. |
| ADR-039 | O plano diário é **determinístico no orçamento** (minutos por pilar, fila FSRS, palavras vencidas/novas, calendário humano da §8 e rotação) e o LLM do A.5 só escolhe uma opção pré-calculada e escreve o "porquê" em PT; resposta inválida/fora do schema/falha de provedor cai para o plano do código, e o plano do dia é imutável depois do primeiro `GET /plan/today` | **aceito** (T7.1, 01/12/2026) | O orçamento e a regra 25/25/25/25 são pedagógicos e não podem depender da latência/variação do modelo; validar a escolha contra as opções computadas torna "o LLM só escolhe e explica" verificável por construção (51 testes). A imutabilidade evita duplicar `ep.activities` e invalidar o histórico de rotação; só `adherence_json` é regravado. O plano nasce no primeiro pedido do dia e o A.5 usa o perfil existente `voice_fast` (sem perfil `planner` novo); o `daily.tick` do scheduler (ADR-065) não tem consumidor `planner`. |
| ADR-040 | O snapshot semanal CEFR tem **duas fontes fechadas**: `source='speechace'` quando o perfil liga `capt_cefr` e a semana tem `cefr_score` persistido (banda modal, empate para baixo), senão `source='rubric'`; na rubrica, `cefr_pron` vem do Azure validado e `cefr_fluency` das métricas medidas, e as bandas de gramática/vocabulário/coerência vêm de **uma** avaliação estruturada do A.6 em que cada banda precisa citar um trecho verbatim de um turno real da semana (citação não ancorada derruba a banda; semana sem as cinco âncoras não grava linha); medida vence opinião (P3) | **aceito** (T7.2, 01/12/2026) | O `cefr_score` do Speechace é o único eixo CEFR verificado por terceiro (e continua bloqueado, ADR-020); a rubrica própria nunca inventa score — citação obrigatória e recusa explícita (`insufficient_evidence`) — e mantém a série histórica comparável. Bandas e limiares ficam em `flags.yaml['cefr']['snapshot']` com fallback no código. |
| ADR-041 | O índice de interferência PB→EN é `I = 100·Σ_t w_t·R_t/W`, com `R_t = Σ_n recurrence_count(n)·(1 − clamp(ewma_mastery(n)))` sobre os `error_nodes` da taxonomia `t` observados na semana (`last_seen_at` na janela), `w_t` pela classe `detect` de `keys.yaml` (`acoustic` 1,0 · `acoustic_prosody` 0,9 · `text` 0,8 · `text_context` 0,6; override em `flags.yaml['cefr']['interference_weights']`) e `W` = palavras do aluno na semana; `W=0` devolve `null` em vez de zero inventado | **aceito** (T7.2, 01/12/2026) | Fórmula única, auditável e normalizada por palavras faladas, para o índice não subir só porque o aluno fala mais; `ewma_mastery` tira do índice o padrão dominado sem apagar a história. `recurrence_count` é cumulativo e só `last_seen_at` recorta a semana — a série de ocorrências por semana ficou proposta, não implementada. O teto 99,9999 é o `NUMERIC(6,4)` da §3.5. |
| ADR-042 | *Mastery gates*: dominar uma unidade/nível exige N demonstrações **consistentes** (as N últimas performances pontuadas todas ≥ limiar; falha recente zera a sequência; menos de N é `insufficient_demonstrations`), config em `flags.yaml['cefr']['gates']` (fallback 3/0,80 unidade e 3/0,75 nível) com **`enabled: false` por defeito**; os seams em `progress_service.upsert_unit_competency` (retira `mastered`) e `assessment.submit_level_test` (rebaixa `advance` para `extend`) são aditivos e no-op com a flag desligada | **aceito** (T7.2, 01/12/2026) | Conceito do Sotto, implementação própria (sem código PolyForm-NC, §7.2). O FreeLingo marcava `mastered` com um único EWMA ≥ 0,80 e avançava com uma nota ≥ 0,75; o gate acrescenta a consistência pedida sem tabela nem migração. OFF por defeito preserva os merges do upstream e deixa a ativação como decisão explícita. |
| ADR-043 | **Episódio diário**: roteiro LLM *grounded* nos 10 cards vencidos + "notas do dia" + 1 chunk pragmático (validador de grounding; 1 tentativa de reparo; fallback determinístico só com factos de entrada), 2 vozes com pausas de repetição **dentro** do MP3, MP3 montado por concatenação dos clipes T3.4 + quadros MPEG silenciosos (**sem ffmpeg**), custo pré-checado contra um limite diário próprio (US$ 0,75) e "notas do dia" aditivas como JSON em `episodes/{user}/notes/{day}.json` | **aceito** (T7.4, 01/12/2026) | A manhã não pode gastar sem teto nem publicar conteúdo que o aluno não escreveu: o validador prova o grounding e o fallback só repete factos de entrada. Sem coluna canónica para as notas, o sidecar no object store evita migração `ep_*` fora da T2.2. O MP3 concatenado funciona em players padrão, mas não foi validado em hardware/iOS; reencode com ffmpeg fica para o deploy se a T9.1 exigir. |
| ADR-044 | O **dossiê do tutor humano** é um documento derivado e determinístico do período: erros fósseis = recorrência × tempo sobre `error_nodes` abaixo do `mastered_threshold`; toda citação é re-verificada contra o verbatim e descartada se não for substring; pronúncia só aparece medida; 3 trechos de áudio reais com URL assinada; cache JSON por `period_key` em `dossiers/{user}/{period_key}.json` no object store e `refresh=true` como única forma de regerar | **aceito** (T7.5, 01/12/2026) | Um tutor humano não pode receber inferência como facto: o documento projeta o que o app mediu/validou, com sessão/turno em cada claim, e por isso é idempotente e auditável. Sem tabela nova (schema §3.5 congelado) o cache reusa o store T3.4; PDF não entrou nesta iteração — o Markdown impresso cobre o uso humano. |
| ADR-045 | Uma **conversa humana** é uma `voice_sessions(kind='human_upload')` normal: `form`/`transcript` entram síncronos e publicam `session.audit_complete`; a gravação WAV PCM16 16 kHz passa por `session.ended` e o grupo `human_ingest` diariza (AssemblyAI `speaker_labels`) e grava **só os turnos do aluno** como `utterances` com áudio/verbatim/métricas; consentimento, modo e proveniência ficam num sidecar JSON (`human/.../manifest.json`) e os cards saem com `source='human_session'`; a v1 ignora `human_upload` (a síntese é da v2) | **aceito** (T7.5, 01/12/2026) | Reutiliza integralmente verbatim → CAPT → audit → `insights_v2` e o contrato `utterance.recorded`, evitando tabela/coluna de consentimento que o schema congelado não tem. A label do falante é a declarada ou a dominante e não identifica a pessoa; só WAV é aceito (m4a/mp3 exigem conversão futura). O backend também publica `session.audit_complete` nestes modos, além do produtor canónico `audit_tracker`. |
| ADR-046 | O **otimizador FSRS pessoal** só promove novos pesos quando o log-loss em validação temporal (últimos 20 % das revisões inter-dias, treino só no passado) é **estritamente menor** que o do preset ativo; empate/regressão rejeita e a tentativa fica no histórico inativo (`ep.fsrs_parameters` imutável: `params`/`log_loss`/`n_reviews`; só `is_active` muda); abaixo de 512 revisões inter-dias não há otimização e, sem o extra `fsrs[optimizer]`, o status é `optimizer_unavailable` com os pesos padrão mantidos | **aceito** (T8.1, 01/12/2026) | Um ajuste de 21 pesos pode piorar a predição em amostras pequenas; comparar candidato e ativo no mesmo held-out temporal com `<` estrito impede que ruído de otimização vire agendamento pior. O histórico append-only torna o rollback um comando (desativar o preset volta aos padrões; `activate` reativa qualquer versão). O limiar efetivo é **640** (512 de treino + 20 % de validação) porque a lib exige 512 no seu lote; entre 512 e 640 o status é `insufficient_training_data`. Reagendar os cards existentes ao ativar passou a ser feito pela ADR-066 (issue #19). |
| ADR-047 | A **auditoria CEFR mensal** é um painel de N examinadores + uma chamada de **juiz separada** (A.6 + addenda), com citação verbatim obrigatória por banda; o veredito fundido (bandas finais com citações, concordância, divergências > 1 banda, plano das 4 semanas e resumo PT) é gravado em `ep.cefr_snapshots.fusion_audit_md` com o marcador `<!-- cefr-audit: YYYY-MM -->` — idempotente por mês, `--force` regera | **aceito** (T8.2, 01/12/2026) | A fusão é o "segundo passo" do A.6 e cabe numa coluna existente da §3.5 (sem migração): o texto ancora no snapshot semanal mais recente do mês e a ausência de snapshot recusa (`no_snapshot_to_attach`) em vez de inventar linha mensal. O painel default é 1 examinador + juiz porque só `diagnostic_frontier` garante `json_schema`; `panel_profiles` aceita N sem código novo. Sem chave, o job sai `SKIP` honesto (`no_provider_key`); desde a issue #18 o disparo é o tick `cefr.audit` do scheduler (ADR-065), sempre com o mês **fechado**. |
| ADR-048 | A **Confidence Trend** do painel é a média móvel de **5 frases** da confiança por palavra medida pelo ASR e persistida no `words_json` (T4.2), com atribuição MIT do EchoWise; sem medida o bloco fica `available: false` e nunca estima um valor | **aceito** (T8.2, 01/12/2026) | É a única confiança **medida** de que o sistema dispõe; uma nota de LLM sobre confiança seria opinião e violaria P3. O estado vazio explícito e a janela constante (`CONFIDENCE_WINDOW = 5`) evitam o painel de vaidade e o número inventado; o painel mostra melhoras e pioras com o mesmo peso. |
| ADR-049 | O **E2E do ciclo fechado** é a prova executável do ciclo: `eval/e2e/` corre os 9 passos da §4 pelos módulos reais com provedores offline (verbatim → CAPT → audit → insights v2 → cards → revisão oral → reinjeção → detector → FSRS) e os 6 passos do minigame, com duas **âncoras** invariantes — o mesmo `utterance_id` atravessa evidência→insight→review→FSRS (`cited_in_insight=true` e `review_log_utterance_id` igual) e o uso espontâneo move o scheduler do card usado enquanto o não usado mantém o `due_at` — e o gate `test_e2e_closed_loop.py` falha se o ciclo regredir; `--live` exige chaves + gravações H1 e **recusa limpa** quando faltam | **aceito** (T9.1, 02/12/2026) | O ciclo deixa de ser uma soma de testes de unidade: a prova é reprodutível offline e barata, e o `--live` nunca inventa uma medição. O E2E offline continua a não exercitar a ponte SSE entre contentores (ADR-027, implementada na issue #17) nem o scheduler dos ticks (issue #18); os passos live de verbatim/CAPT/prosódia continuam "a medir" (issue #20). |
| ADR-050 | Os **backups são herméticos nos testes**: `infra/backup/verify_restore.py --selftest` prova o contrato sem Docker (roundtrip de uma fixture SQLite com a forma de `ep.utterances`, `manifest → tar → extract → sha256` com deteção de byte alterado, PGDMP + `pg_restore --list` — "skipped" honesto quando o cliente não existe — e a aritmética de retenção); o `pg_restore` real só corre no drill numa base descartável `ep_restore_drill` (`restore.py drill --execute`) e a produção exige `--allow-production` | **aceito** (T9.2, 02/12/2026) | O CI não depende de um Postgres real nem de Docker para validar o backup, mas o critério "restauração testada" é o **drill**, não o unit test: o `--selftest` é a defesa contra regressões silenciosas e o drill semanal (cron/systemd) é a evidência operacional — por isso a agenda faz parte do critério de aceite. |
| ADR-051 | **Retenção de áudio**: os áudios brutos do aluno (`utterances/` e o áudio de `takes/`) expiram após **90 dias** (ADR-006), configurável por `EP_AUDIO_RETENTION_DAYS` → `config/flags.yaml:audio_retention_days` → 90, com kill switch `EP_AUDIO_RETENTION_ENABLED`; o áudio pago/gerado (`cards/`, `words/`, `scripts/`, `episodes/`) e os documentos derivados (`dossiers/`, manifestos de consentimento em `human/`) são **preservados**, e apagar o áudio nunca apaga a evidência (verbatim, métricas, CAPT, FSRS). O "apagar meus áudios" é `DELETE /api/ext/privacy/audio`: apaga todas as gravações do titular independentemente da idade, limpa `audio_s3_uri`, é idempotente e responde `503` (nunca finge) se o store falhar; `GET /api/ext/privacy/audio` mostra a política e os bytes guardados | **aceito** (T9.2, 02/12/2026) | A janela é uma decisão de privacidade do produto, não uma limpeza técnica: "desconhecido ≠ expirado" (objeto sem idade conhecida não é apagado) e o kill switch não bloqueia o direito de exclusão do titular. A UI de configurações ainda não tem o botão (proposta registada na nota da T9.2); consequência: a timeline de um dossiê antigo só tem áudio dentro da janela e a UI futura deve dizê-lo. |
| ADR-052 | O **gitleaks** corre em duas passagens no job `secrets` do CI: o intervalo do evento (gitleaks-action, comenta no PR) **e a história inteira** (`gitleaks git --log-opts=--all`, `fetch-depth: 0`) com o binário **8.24.3 fixado por versão e SHA-256**; a allowlist (`.gitleaks.toml`) estende as regras por omissão e só aceita placeholders documentados — nunca caminhos | **aceito** (T9.2, 02/12/2026) | Uma chave apagada entre duas execuções continuaria no histórico do git; o scan da história inteira é o que faz "segredos fora do git" ser verificável. Um segredo encontrado resolve-se por **revogação + rotação**, nunca por reescrita de histórico (política de merge). O `secrets` é dependência do `build`, o gate da ruleset. |
| ADR-053 | O **deploy de uso diário** é `docker compose --profile ext up -d --build` (mais os perfis opcionais `voice` e `capt`): backend/workers/frontend buildados do fork (as imagens `ghcr.io/artcc/*` não têm `app.ext`), `config/`+`content/` montados ro, MinIO e `EP_SERVICE_TOKEN` obrigatórios por `${VAR:?}` (nenhum segredo literal no compose), Caddy como frente HTTPS (Let's Encrypt com domínio; CA interna ou certificado Tailscale no local) e pgvector 16 na mesma base do upstream | **aceito** (T9.2, 02/12/2026) | O Dockerfile do fork usa a raiz do repo como contexto, portanto update de conteúdo/config é `git pull` + restart, não rebuild. O workflow upstream `Build and publish Docker images` (push a `ghcr.io/artcc/*` com o token do fork) continua a falhar em cada push a `main`; **decisão: não tocar** para manter o merge do upstream barato — o deploy e o release do fork não dependem dele (§R6). |
| ADR-054 | O **release é automático e calculado**: o release-please mantém a linha da extensão com `initial-version: 0.1.0` e abre o PR de release no `main`; o workflow `release-from-changelog` lê a versão e as notas do `CHANGELOG.md`, cria a tag/release `v*` só quando ela ainda não existe (idempotente) e a tag `v*` é **imutável** por ruleset. `v0.1.0` foi tagged/released em **02/12/2026** (release PR #10) | **aceito** (T9.2, 02/12/2026) | Versão é cálculo (SemVer pelos Conventional Commits), não digitação, e a publicação é reprodutível a partir do changelog. `release-please` + `release-from-changelog` são os caminhos de release do fork; o `docker-publish` do upstream não faz parte do release. A imutabilidade da tag impede retroceder uma versão publicada (reverter um `BREAKING CHANGE` publicado exige novo MAJOR). |
| ADR-055 | As chaves BYOK são cifradas em repouso com **AES-256-GCM** em `ep.provider_credentials`, com a chave-mestra **fora da base de dados** (`EP_BYOK_SECRET` ou HKDF-SHA256 de `SECRET_KEY`), AAD = provider e envelope `v1.<base64url(nonce12‖ciphertext‖tag16)>`; a validação é **online antes de guardar**, o par validação/save tem rate limit de 5/15 min por utilizador e nenhuma resposta devolve a chave (só `last4`) | **aceito** (PR #26, 02/12/2026) | OWASP ASVS V13/V14 e Key Management (dossiê Q5/Q9): AEAD com chave fora da BD, `last4`/`key_version`/`validated_at` para identificação e rotação, hosts fixos no código (sem `base_url` configurável → sem SSRF), logs mascarados e `429` no abuso. `cryptography>=46` entra por causa disto (§3.9). Um erro de decifra (chave-mestra mudada) expõe-se como `configured=false` + `error`, nunca como fallback silencioso para o ambiente. |
| ADR-056 | O BYOK é **de instância** (single-tenant): as duas chaves pertencem à implantação, não a cada utilizador; a chave efetiva resolve-se em `app.ext.providers.keys` com precedência estrita **BD > ambiente** e cache de 30 s, e todos os consumidores (router, TTS, verbatim, workers e voice-engine via `GET /internal/providers/keys`) leem essa chave efetiva | **aceito** (PR #26, 02/12/2026) | Uma conta OpenAI/OpenRouter serve o laboratório pessoal inteiro; um cofre por utilizador só faria sentido multi-tenant (dossiê Q5). A cache curta faz a UI mudar a chave sem deploy nem reinício; a precedência estrita é o que faz a UI mandar. `llm_router` sem chave devolve `FakeRouter`, nunca uma chave inventada. |
| ADR-057 | A **costura de autenticação** fecha-se: `app.ext.api.deps.current_user` valida o access token HS256 do upstream (`app.core.security`), resolve `users.id` na BD do upstream (utilizador inativo recusado) e devolve `CurrentUser`; sem token ou inválido → **401**, stack de auth indisponível → **503** | **aceito** (PR #26, 02/12/2026) | Fecha a issue #16 e o **501** que todas as rotas `/api/ext/*` respondiam em produção. A importação do stack upstream é preguiçosa (a imagem de testes da extensão não instala PyJWT/bcrypt) e a suíte mantém `dependency_overrides`; o caminho válido foi coberto pelos seams `_decode_token`/`_load_active_user` com monkeypatch, porque a validação real exige o backend completo. Corrigiu-se também (1 linha) um `SyntaxError` herdado do upstream em `app/core/deps.py`, sem o qual o backend não importa. |
| ADR-058 | O runtime só usa **OpenAI (direto) e OpenRouter**: `flags.yaml` publica `providers: [openai, openrouter]` e `byok_required: true`; nenhum Azure, AssemblyAI, Cartesia, ElevenLabs, Deepgram ou Speechace em runtime, e os perfis CAPT ficam `provider: none` / `enabled: false` | **aceito** (PR #26, 02/12/2026) | Dossiê Q4/A5: o OpenRouter cobre texto/raciocínio e áudio HTTP, mas não há realtime nem avaliação de pronúncia em nenhum dos dois (Q7/A3). O código e as `*_API_KEY` dos motores antigos ficam no repositório para forks que reativem o perfil; a lista `forbidden_models` continua a proibir os modelos áudio legados, exceto o caminho documentado `gpt-4o-mini-tts`/`whisper-1` (ADR-060/ADR-061). |
| ADR-059 | O motor full-duplex preferido é o **GPT-Live** (`realtime.api: live`, `gpt-live-1.1`, `wss://api.openai.com/v1/live/sessions`), com protocolo **próprio** (não é compatível com `/v1/realtime`); o `gpt-realtime-2.1` (`api: realtime`, `semantic_vad`) é o fallback de runtime e a cascata fica como degradação de fork / `EP_VOICE_ENGINE=cascade` | **aceito** (PR #26, 02/12/2026) | Dossiê Q1/A1 (turn-taking 0,798 s vs 1,41 s). A chave continua só no worker (ADR-009) e a falha de handshake cai para o Realtime sem duplicar `session.ended`; `ep.voice_sessions.engine` continua a persistir `realtime` para os dois motores (o `live` é interno do worker). O handshake e a latência de São Paulo **não foram medidos** (sem chave real): os nomes de campo/eventos do protocolo são o contrato do dossiê e ficam por confirmar no primeiro run. |
| ADR-060 | O **verbatim** corre em `gpt-transcribe` com o prompt de fidelidade (fillers, falsos inícios, repetições e autocorreções preservados); word timings só existem pela segunda passagem **`whisper-1`** (`verbose_json` + `timestamp_granularities[]`), configurada com `timing_until: "2027-02-26"`; depois do shutdown o worker devolve `words=None` e MLR/pausas internas ficam **não medidos**, mantendo WPM por duração e pausas por VAD | **aceito** (PR #26, 02/12/2026) | Dossiê Q2/A2: o `gpt-transcribe` não devolve timestamps nem tem parâmetro de disfluências — o prompt de fidelidade é o substituto documentado e a segunda passagem é o único caminho OpenAI para timing, com prazo. Nada é estimado: o `transcript_verbatim` continua a ser evidência e `metrics=null` é o estado honesto (§3.7). |
| ADR-061 | O TTS primário é **`gpt-4o-mini-tts` em `POST /v1/audio/speech`** (MP3, `instructions` até 4096 chars, `speed` 0,25–4,0) para cards, HVPT e episódio; está **depreciado** (shutdown **06/01/2027**) e o seu substituto nomeado `gpt-realtime-2.1-mini` só existe via sessão Realtime, pelo que o `alt` responde `TTSEngineUnavailable` com a nota de migração nesta release | **aceito com dívida datada** (PR #26, 02/12/2026) | Dossiê Q3/A4/S10/S11. O HVPT usa 4 das 13 vozes documentadas e pede o acento US/UK/AU/IN por `instructions` — **best-effort**, sem promessa de acento nativo e sujeito a QA humano (§R4). O preço por minuto é oficial (`US$ 0,015/min`); o preço por caractere do ledger é derivado (`[15, 25]`/1M) até haver medição. |
| ADR-062 | A **avaliação de pronúncia** fica desligada por configuração (`capt_primary`/`capt_cefr`/`capt_local`: `provider: none`, `enabled: false`); a UI e os relatórios dizem **"não medido"** e nenhuma nota, IPA ou achado fonético é fabricado | **aceito** (PR #26, 02/12/2026) | Materializa P3/R3 no caminho de produção: não há API de pronúncia acústica na OpenAI nem no OpenRouter (dossiê Q7/A3) e um score inventado seria pior do que a ausência. O código Azure/Speechace/SpeaKoach fica para forks que reativem o perfil com um novo §R3; a evidência acústica existente (quando medida) continua validada contra o schema canónico. |
| ADR-063 | Os catálogos i18n do frontend (`frontend/messages/*.json`, 15 locales) são **recuperados do build publicado do upstream e commitados**, com um teste-guarda; o texto novo do BYOK usa literais PT/EN e **não** edita os catálogos | **aceito** (PR #26, 02/12/2026) | Os catálogos estavam *untracked* no fork e sem eles as páginas `next-intl` não compilavam; recuperá-los do build do upstream é a fonte fiel e o teste-guarda (mesmos namespaces em todos os locales) evita divergência silenciosa. Não editar os catálogos mantém o merge do upstream barato (§0.1). |
| ADR-064 | Os embeddings do grafo de erros passam a **`text-embedding-3-large` com `dimensions: 1536`** (um modelo por índice), mantendo o contrato `vector(1536)` da ADR-010 | **aceito** (PR #26, 02/12/2026) | Dossiê Q6/S29: melhor recall no **mesmo** índice pgvector; o default 3072 não cabe no índice atual. Preço oficial US$ 0,13/1M tokens. A ADR-010 fica confirmada no contrato de dimensão e substituída no modelo. |
| ADR-065 | O **scheduler dos ticks** é um processo próprio (`python -m app.ext.scheduler`, serviço `scheduler` no compose, perfil `ext`) que publica `daily.tick` (05:00), `weekly.tick` (segunda 04:00) e `cefr.audit` (1.º dia 04:00) em `America/Sao_Paulo`; cada período tem marcador idempotente (`ep:scheduler:<event>:<chave>`, TTL 2/9/40 dias) reclamado antes do publish e `--once` serve cron/systemd; `weekly.tick` e `cefr.audit` reportam o período **fechado** (semana/mês anterior) | **aceito** (issue #18, PR #31, 05/12/2026) | Sem produtor, `episode`, `audio_retention`, `cefr_snapshot`, `fsrs_optimizer` e `cefr_audit` só corriam por CLI. O lookback não é cosmético: com a semana corrente o `cefr_snapshot` gravaria uma janela de 4 h e o mês corrente é sempre recusado por `month_in_progress`. O marcador antes do publish troca uma possível duplicação por uma janela de perda ("processo morre entre claim e publish"), nunca duplica; o serviço assume uma instância e o CLI recusa o transporte em memória (não faz fan-out entre processos). `EP_SCHEDULER_ENABLED`/`EP_SCHEDULER_POLL_S` controlam-no. O `planner` continua a nascer no primeiro `GET /plan/today` (ADR-039) — não há grupo de worker `planner`. |
| ADR-066 | Quando um preset de `ep.fsrs_parameters` ganha outra versão ativa (**promoção** do otimizador, `activate` histórico ou **rollback**), o grid é reparado por `reschedule_preset`: relê cada card/word com estado + histórico *append-only*, reconstrói `fsrs.Card`/`ReviewLog` com os helpers existentes e aplica `Scheduler.reschedule_card` sob os pesos ativos, gravando só `fsrs_state_json`+`due_at`; card sem logs é *skipped*, card ilegível é *failed* sem abortar, a ativação corre em SAVEPOINT (falha do replay nunca a desfaz) e `python -m app.ext.srs.optimizer reschedule --user-id N --preset P [--dry-run]` re-sincroniza com os pesos atuais sem ativar | **aceito** (issue #19, PR #33, 05/12/2026) | Antes disto uma promoção só afetava revisões futuras: o `due_at` do grid misturava versões de pesos. O replay usa os logs como evidência (nunca escreve logs, status ou tags) e desliga a fuzz para ser determinístico. `repo.save_fsrs_parameters` passou a guardar o array canónico de 21 pesos (um mapping era incompatível com `load_active_parameters`). Continua **não medido** com dados reais: o extra `fsrs[optimizer]` não está instalado e nenhuma promoção real foi exercitada. |
| ADR-067 | **Independência do upstream e rebrand para Capi Languages:** o remote `upstream` foi removido, os workflows herdados de build de imagens do FreeLingo foram apagados, o lar `english-project` foi renomeado para `capi-languages` no GitHub, a identidade visual/textual passou a Capi Languages (README, metadata, ícones, e-mails, i18n, imagens), o tutor passou de "Lingu" para **Capi** e o avatar 3D antigo foi renomeado para nomes neutros (`components/avatar3d`, `public/models/capi.glb`). A licença AGPL-3.0 e a atribuição ao FreeLingo/Arturo Carretero Calvo são mantidas em `LICENSE`/`README`/`THIRD_PARTY_NOTICES.txt`; o código continua a poder ser proposto ao projeto original de forma voluntária, mas sem remote nem merge mensal | **aceito** (06/12/2026) | Manter o `upstream` criava merges mensais impossíveis (o fork divergiu com o schema `ep`, o tutor e o avatar) e mantinha workflows que falhavam em todos os pushes (publicação em `ghcr.io/artcc/*`). A independência não elimina a obrigação AGPL: o código derivado continua AGPL e a atribuição fica explícita. As referências históricas ao FreeLingo em §R1–§R5 não são reescritas — são registo do que foi verificado e executado. |
<!-- END:R3 -->

## R4. Medições e avaliações

<!-- BEGIN:R4.1 -->
**R4.1 · Latência e custo por modo** *(T2.1 cache hit; T3.3 Modo A; T4.1 Modo B; T9.1 final)*

| Data | Modo/perfil | p50 (ms) | p95 (ms) | Cache hit | Custo R$/h | Medido de |
| :-- | :-- | :-: | :-: | :-: | :-: | :-- |
| 01/12/2026 | Modo A · cascata (elite) | a medir | a medir | a medir | a medir | a medir (SP) |
| 01/12/2026 | Modo B · realtime (elite) | a medir | a medir | n/a | não medido: `cost_usd_per_1m_audio` fora do ledger | a medir (SP) |

**Medições de suporte (01/12/2026):** a bifurcação do áudio da T4.2 custa **0,43 ms de `push` + 0,54 ms com o `cut`** por turno de 5 s (250 frames; pior frame 28,6 µs), e 1 000 frames custam 1,78 ms — bem abaixo do orçamento de 20 ms, com o upload fora do caminho do diálogo. A alternância A↔B é decidida pelo `engine` do contexto, sem recarregar a página, e cai para a cascata **com motivo** quando falta `OPENAI_API_KEY` ou o perfil de orçamento não liga `realtime` (§2.5); falha de *handshake* com a chave presente encerra a sessão em vez de degradar em silêncio. O Modo B mede `realtime_connect`, `first_audio_delta` e `total`, mas o campo `measured_from` fica vazio (`MEASURED_FROM_TODO`) até uma execução real de São Paulo — por isso as linhas de p50/p95 continuam **a medir**.

**Modo 4/3/2 (T5.3, 01/12/2026) — factos offline apenas.** As rodadas vêm do YAML canónico (`content/protocols/four_three_two.yaml`): 4/3/2 = **240/180/120 s** e 3/2/1 = **180/120/60 s**; 2–3 correções entre as rodadas 1 e 2, sinais de **60/30/10 s** e tutor mudo durante a entrega. O motor é decidido por `EP_FOUR_THREE_TWO_ENGINE` (`auto|cascade|realtime`): `auto` pede realtime quando o perfil liga `realtime` **e** existe `OPENAI_API_KEY`, caindo para a cascata com motivo registado; uma sala criada como cascade continua cascade e o custo de latência não é pago. `pytest services/voice-engine` → **189 passed** (inclui 52 testes do protocolo, medidos offline). As latências do protocolo (sinal, feedback entre rodadas, ida-e-volta) continuam **a medir** — sem chaves e sem worker em us-east.

**Planejador diário (T7.1, 01/12/2026) — factos offline, sem latência live.** O plano é determinístico no orçamento
(60 min, 25/25/25/25 com ±5 pp semanais; fila FSRS, palavras vencidas/novas, últimos 4/3/2 e calendário humano da
§8) e o A.5 (`voice_fast`, `structured`) só escolhe opções pré-calculadas e reescreve o "porquê" (15–400 chars);
resposta inválida/falha de provedor cai para o plano do código. `GET /plan/today` gera-o no primeiro pedido do dia e
persiste em `ep.daily_plans`; a aderência semanal soma minutos reais por pilar de `voice_sessions`,
`word_game_sessions` e `activities` concluídas. Custo do A.5: **1 chamada/dia** no `voice_fast`, registada em
`ep.provider_usage` com `meta.day` + `prompt_sha256`; o valor medido fica **a medir** na primeira semana de uso e não
entra no p50/p95 da voz (não é caminho de diálogo). A latência e o custo live dos Modos A/B continuam **a medir**
(sem chaves e sem worker em us-east); o episódio diário tem o seu próprio teto de custo (US$ 0,75/dia, §3.6) e
também não entra nesta tabela.

**Estado final (T9.1, 02/12/2026) — p50/p95 por modo continuam `a medir`.** Não há chaves de provedor nesta
máquina nem as gravações da H1 (§R4.3); nenhum número é inventado e a **issue #20** mantém o critério de
fecho. O caminho está pronto e é reproduzível:

```powershell
python eval/e2e/run_closed_loop.py --live --audio-root <pasta> --budget 1.0 --report eval/reports/e2e_live.json
python eval/eval_latency.py --input <turns.json> --report eval/reports/latency.json   # nearest-rank por etapa; alvos §9
python scripts/usage_report.py      # custo/h real do ledger (T2.3) contra as estimativas da §2.5
```

O `--live` do E2E **recusa limpo** sem `ASSEMBLYAI_API_KEY`, `AZURE_SPEECH_KEY`, `OPENROUTER_API_KEY` e as
gravações d01/d10, listando o que falta. **Medição de suporte (não é a meta §9):** o E2E offline orquestra os
9 passos em **p50 28,0 ms / p95 169,5 ms** (9 amostras, provedores falsos; o insight v2 é o passo mais caro —
`telemetry.local_stage_latency_support`). O custo de *fixture* segundo a tabela canónica é **US$ 0,060948**
para 6,4 s de fala + 24 clipes TTS; por hora daria **R$ 190,96/h** (`cost_comparable=false`, explicitamente
"NOT a live measurement", não comparável à estimativa elite de R$ 22,70/h; só o tráfego de diálogo daria
R$ 15,66/h). O ledger T2.3 registou as 34 chamadas por provedor; o cache-hit do prefixo mede-se no primeiro
run real.
<!-- END:R4.1 -->

<!-- BEGIN:R4.2 -->
**R4.2 · Avaliação do SpeaKoach** *(T0.3; atualizada pela T6.4)*

**Estado (01/12/2026): parcial.** O clone raso do `wzsyyh/SpeaKoach` (commit `5ce9aba8`, versão 0.3.1 no
`pyproject.toml`) foi auditado ficheiro a ficheiro. O eval dinâmico **não foi executado**: o host do autor
(Windows) não tem Docker Desktop nem distro WSL, `espeak-ng`/torch/transformers não estão instalados e as
3 sessões humanas de 5 min (👤) não foram feitas. Por isso tempo de reavaliação de take, qualidade
percebida e falsos positivos percebidos ficam explicitamente **não medidos**; os números marcados "doador"
são publicados pelo próprio SpeaKoach, não medidos aqui. Os comandos exatos que o 👤 deve correr estão em
`.work/roadmap/T0.3.md` (git-ignored).

**Componentes candidatos, acoplamento e licença** (MIT, `LICENSE:1-21`):

- **Estúdio de Takes (UI):** `web/src/components/chat/UserBubble.tsx` (marcação âmbar/vermelho por palavra
  + IPA esperado × ouvido), `PushToTalkButton.tsx`, `lib/recorder.ts`, `FeedbackBlock.tsx` (3 registos).
  React 18/Vite/Tailwind 3, servidor próprio por `/api/transcribe`, `/api/assess` e `/api/tts`; **nada de
  Next.js**. Estratégia: reimplementar a casca em `frontend/src/features/studio/` e `_shared/audio/`
  (T6.1), com atribuição. O doador **não tem** seletor de registo, áudio-guia 0,75x/1,0x/1,15x, melhor
  nota, progressão por nota, teto de 5–8 repetições nem abertura em Again/Hard; as faixas de cor
  (0–39/40–69/≥70) foram re-derivadas para âmbar 70–79 / vermelho <70 (T6.1).
- **Alinhador CTC/GOP:** `speakcoach/pronunciation/align.py` (Viterbi CTC vetorizado em numpy),
  `gop.py`, `phoneme_model.py` (wav2vec2 `facebook/wav2vec2-lv-60-espeak-cv-ft`) e `g2p.py`
  (phonemizer/espeak-ng). CPU-only (`config.py` cai para cpu); MIT. Estratégia: copiar `align.py` +
  `gop.py` com atribuição e isolar inferência/G2P em `services/capt-local/` (T6.4), sem versionar pesos.
- **Comparador de IPA:** não é módulo separado — vive em `pronunciation/__init__.py` (IPA esperado ×
  predito por palavra, score por fonema, piso 0,72 para "a", dica se o pior fonema < 0,55) e no contrato
  `AssessResult`. Estratégia: reimplementar a agregação para o nosso `acoustic_evidence` (T5.1).
- **3 registos (casual/native/formal):** `speakcoach/feedback.py` (prompt JSON com
  `casual`/`formal`/`native`) e `speakcoach_api/routes/chat.py`; é LLM puro, sem pós-processamento, e o
  doador usa também casual/neutral/formal. Estratégia: reimplementar o prompt no Apêndice A via
  `llm_router`, fixando a tríade canónica.
- **HVPT/pares mínimos:** o doador **não implementa** ABX nem multi-voz; só o mecanismo
  `(esperado, ouvido) → dica` (dados de mandarim → trocar pelos mecanismos PB de `pb_en.yaml`) e a
  agregação `weakest_phonemes`. Os estímulos com ≥4 vozes vêm da T3.4/T6.4.

**Verificação estática (reproduzida em 01/12/2026):** `python -m compileall` compila os **37** ficheiros
`.py` dos três diretórios (exit 0); `tests/test_align.py` passa **4/4** (50 lattices aleatórios contra uma
implementação de referência) com benchmark de **24–31 ms** por Viterbi (30 s de áudio, 1 500 frames,
60 fonemas, CPU) em duas execuções; `tests/test_progress_metrics.py` passa **3/3**. O benchmark do
alinhador **não é** tempo de reavaliação de take: o runtime real é dominado pela inferência wav2vec2,
upload e decode. O doador publica estabilidade determinística em 8 repetições (média 1,000, desvio 0,000)
e discriminação áudio bom × ruim (1,000 × 0,558) — números **do doador**, não reproduzidos aqui.

**Tempo de reavaliação de take:** **não medido** (sem Docker e sem runtime). No código, o fluxo é rewind
no cliente → gravar → `/api/transcribe` → `/api/assess` (síncrono, upload ≤25 MB), com modelos
pré-carregados no startup; o alvo do T5.1/T6.1 é **< 2 s p50**.

**Falsos positivos percebidos:** **não medidos** (sem as sessões humanas). Risco documentado pelo doador:
instabilidade em função fraca (artigo "a"), tratada com regra de G2P contextual e piso de score; os
limiares do doador (dica < 0,55, `exp(gop/1,5)`) são heurísticos não calibrados contra fala de
brasileiro.

**Limitações:** `requires-python <3.13`, `numpy<2.0`, `espeak-ng`/`ffmpeg` de sistema e GPL no G2P; o L1
do doador é mandarim (tabela de dicas e copy a refazer); UI React 18/Vite ≠ Next 16/React 19; a chave do
OpenRouter fica em texto claro no SQLite do volume; sem Docker nesta máquina, a avaliação humana e a
medição de latência/FP ficam pendentes.

**T6.4 (01/12/2026) — primeiro transplante efetivo:** o alinhador CTC e o GOP (`align.py` e `gop.py`,
MIT, commit `5ce9aba8`) vivem em `services/capt-local/`, com atribuição no bloco [14] do
`THIRD_PARTY_NOTICES.txt`; o teste de referência (50 lattices aleatórios) foi reaproveitado como teste de
equivalência do Viterbi. A **latência real do CAPT local continua não medida** (faltam pesos wav2vec2
~1,2 GB, torch e espeak-ng nesta máquina); o modo offline segue atrás da flag `capt_local` (false nos três
perfis) e não está conectado ao backend.
<!-- END:R4.2 -->

<!-- BEGIN:R4.3 -->
**R4.3 · Golden set, roteiro de gravação e resultados** *(T1.2 cria; T3.5, T4.2, T6.3 registram resultados)*

**Estado (01/12/2026):** o manifesto tem **30 amostras** (10 baseline, 15 com erro deliberado, 5 controles nativos), cobre as **8/8** taxonomias e está em `eval/golden/manifest.yaml`. Nenhum áudio existe ainda: **a H1 (§8) é o bloqueio** — é você quem grava. O manifesto é versionado, o áudio não (MinIO ou pasta local via `--audio-root`).

**Roteiro de gravação (leia exatamente o texto, com o erro quando houver):**

| ID | O que ler | Versão correta |
| :-- | :-- | :-- |
| g01–g10 | 2 min de fala livre sobre o trabalho (×2), pares mínimos `ship/sheep bit/beat live/leave fill/feel`, role-play recusando prazo, 4/3/2, status de 60 s, arquitetura em 90 s, discordar do gestor, "fale sobre você", números e datas | — |
| d01 | "The **ship** left the sheep behind" com /ɪ/ → /i/ | The ship left the sheep behind. |
| d02 | "That was a **bed** decision" (/æ/ → /ɛ/) | That was a bad decision. |
| d03 | "The room is **full**" com /ʊ/ → /u/ | The room is full. |
| d04 | "The **is-kai** is clear" (epêntese em *sky*) | The sky is clear. |
| d05 | "We **work-ed** all night" (-ed como [ɪd]) | We worked all night. |
| d06 | "Let's talk **abou-tchi** the deadline" (/t/ + /i/ → [tʃ]) | Let's talk about the deadline. |
| d07 | "The **dʒu** date moved" (/d/ + /u/ → [dʒ]) | The due date moved. |
| d08 | "I **would have** gone…" sem reduzir *have* a schwa | I would have gone to the meeting if I had known. |
| d09 | "Send me the **re-CORD**" (acento deslocado) | Send me the **RE-cord**. |
| d10 | "**Is** very important to align the timeline" (sem *it*) | **It**'s very important to align the timeline. |
| d11 | "**Am** going to check with the team" (sem *I*) | **I**'m going to check with the team. |
| d12 | "I'll check later" sem o objeto *it* | I'll check **it** later. |
| d13 | "Will be decided tomorrow, if it decides" (passiva com *se* literal) | It will be decided tomorrow. |
| d14 | "We need to make a **fast** decision" | We need to make a **quick** decision. |
| d15 | "I'll see if I can, I don't know, maybe" (recusa evasiva) | I can't commit to two weeks, but I can deliver the first milestone by Friday. |
| n01–n05 | TTS nativo (us, uk, au, in) lendo as frases corretas de d01, d10, d14, d15, d13 | — |

**Métricas e fórmulas** (todas calculadas por `eval/eval_*.py`):

- **Preservação de erros no verbatim** = erros anotados ainda visíveis no verbatim / erros anotados. Erros acústicos não são julgáveis por texto e são reportados à parte.
- **Recall e precisão do sintetizador, por taxonomia** = padrões corretamente identificados / padrões anotados; precisão = identificados corretos / todos os identificados.
- **F1 de *fillers*** = 2·P·R / (P + R), com P e R sobre `um, uh, er, ah, hmm, erm, you know, like`.
- **Precisão dos achados fonéticos** = achados que casam (mesma palavra **e** mesma taxonomia) / todos os achados; **detecção** = erros fonéticos detectados / 9 anotados.
- **Latência** = percentil *nearest-rank* por etapa (`stt`, `eot`, `llm_ttft`, `tts_ttfb`, `network`) e total por modo; metas da §9.

**Como rodar:** `python eval/common.py --check` valida o manifesto; `python eval/eval_verbatim.py --dry-run`, `python eval/eval_capt.py --dry-run`, `python eval/eval_latency.py --dry-run` imprimem o plano sem tocar em provedor nenhum. `--live` exige a chave do provedor e só passa a existir nas T4.2 (verbatim) e T5.1 (CAPT).

**Resultado do verbatim (T4.2, 01/12/2026):** a preservação e o F1 de *fillers* **não foram medidos** — não há gravações (H1) nem `ASSEMBLYAI_API_KEY`. O avaliador está completo: `--self-check` (a anotação contra si mesma) devolve **preservação 1,0 (7 verificáveis, 8 acústicas não verificáveis)** e **F1 nulo**, e o *gate* sai `SKIP` — os `expected_verbatim` do manifesto são texto roteirizado, sem `um/uh`, e o F1 só existe depois de anotar os *fillers* das falas livres da H1. O *gap* de normalização exige o baseline do STT do diálogo (`--dialogue-root`, um `<id>.dialogue.txt` por amostra); sem ele o relatório grava `null`, nunca um número inventado. O *gate* (preservação ≥ 0,90 e F1 ≥ 0,70) só falha com código 1 quando houver pelo menos 5 anotações verificáveis **e** fillers anotados; caso contrário sai `SKIP` com código 0.

**Resultado do sintetizador v2 (T6.3, 01/12/2026):** os gates de §7 T6.3 estão implementados em
`eval/eval_synthesizer.py` (limiares no manifesto: recall sintático ≥ 0,75, precisão fonética ≥ 0,80 e
controle nativo = 0 achados após o validador). **Não medidos com o modelo**: sem chaves e sem as gravações
da H1, as sessões v2 do golden set (3 desvios fonéticos anotados + 1 padrão sintático + 1 controle
nativo) são `model_output` *hand-authored*; o replay offline mede o validador, o scorer e os gates, não a
qualidade do modelo. Resultado do *harness* (reproduzido em 01/12/2026): recall sintático **1,00 (1/1)**,
precisão fonética **1,00 (3/3)**, controle nativo **0 achados e 0 padrões**; a v1 mantém recall/precisão
**0,83/0,83** e o gate PASS. Sem fixtures o relatório grava `null` e o gate sai `NOT MEASURED` (exit 0),
nunca 0% nem PASS fabricado. A medição real exige `eval/eval_synthesizer.py --live` com A.3 revisto +
gravações e orçamento aprovado (o `--live` de v2 ainda não está implementado).

**Janela de auditoria (T6.4b, 01/12/2026):** o p95 real de verbatim+CAPT depois de `ended_at` **não foi
medido**; `EP_SESSION_AUDIT_TIMEOUT_S=90` continua o default canónico da §3.6 e será calibrado com os dados
da primeira semana. A preservação de erros no verbatim continua bloqueada pela H1 (sem gravações e sem
`ASSEMBLYAI_API_KEY`), como registado acima.
<!-- END:R4.3 -->

<!-- BEGIN:R4.4 -->
**R4.4 · CAPT: precisão no golden set e comparativo Azure × Speechace** *(T5.1, T5.2)*

**Estado (01/12/2026): implementado, não medido.** Azure PA (T5.1) e Speechace v9 (T5.2) têm cliente,
normalização para `acoustic_evidence`, persistência idempotente, ledger por requisição e avaliadores
completos (`eval/eval_capt.py`; `python -m app.ext.capt.speechace --live --max-units N`; comparador sem
custo a partir dos dois relatórios). Nenhuma chamada real foi feita: não há `AZURE_SPEECH_KEY` nem
`SPEECHACE_API_KEY` nesta máquina e as gravações da H1 não existem, por isso os gates saem `SKIP` (nunca
"0%").

| Data | Motor / perfil | Deteção (≥70%) | Precisão | p50 take (≤2 s) | Custo | Fonte |
| :-- | :-- | :-: | :-: | :-: | :-: | :-- |
| 01/12/2026 | azure · `capt_primary` (en-GB + prosódia en-US, ADR-019) | a medir | a medir | local: 800 ms com transporte falso (400 ms/requisição); real a medir | US$ 1,30/h (base 1,00 + prosódia 0,30; valores não verificáveis na §R1) | `eval_capt.py --dry-run`: 30 amostras, 0 áudio, gate SKIP; SLA testado em `test_takes.py` |
| 01/12/2026 | speechace · `capt_cefr` (perfil ultra) | a medir | a medir | a medir | US$ 125/mês fixo (não verificável na §R1); ledger grava `units_15s` com `cost_usd=0` | avaliador e CLI prontos; sem chave e sem H1 |
| 01/12/2026 | comparativo Azure × Speechace | — | — | — | — | **pendente**: exige os dois relatórios no mesmo golden set; `build_comparison` recomenda `keep` só com ≥70% de deteção **e** ≥10 p.p. sobre o Azure, senão `drop` |

**Factos e limites:** o take síncrono usa **2 requisições concorrentes** (accuracy en-GB + prosódia
en-US), uma linha de ledger por requisição; o custo do avaliador `--live` conta 2× o áudio quando o locale
do plano não é en-US. `MAX_SEGMENT_MS=30 s`, `PROSODY_CONFIDENCE_THRESHOLD=0,75` e
`MISPRONUNCIATION_THRESHOLD=60` são recomendações documentadas do provedor e continuam **constantes de
módulo** — a proposta de `flags.yaml['capt']` não foi aplicada (ver §R5 T5.1). O Speechace é síncrono
(`evaluate()`), não publica evento próprio e o comparativo de deteção só olha amostras roteirizadas.
<!-- END:R4.4 -->

<!-- BEGIN:R4.5 -->
**R4.5 · Histórico de prompts** *(T2.4 e donos dos blocos do Apêndice A)*

| Data | Prompt | Mudança | Taxa de aprovação nos evals |
| :-- | :-- | :-- | :-: |
| 01/12/2026 | tutor_core · tutor_tail · realtime_variant | Revisão guiada pela suíte: `attempt`/`clues_given` explícitos na cauda, regra de segunda tentativa, proibição de vocabulário de pronúncia sem `[ACOUSTIC_EVIDENCE]`, exceção do bloco ENDING ao teto de 3 frases, troca de situação após 3 turnos a evitar o alvo; variante Realtime com as mesmas regras em 7 linhas. | 100% offline (116/116) e 8/8 controlos; live pendente. |
| 01/12/2026 | synthesizer | Input explicitado como JSON (session, learner_profile, utterances, error_nodes, taxonomy, activity_map, fluency_metrics, limits); citações só de turnos do aluno; escala de `severity`; `pattern_key` estável; atividades presas ao mapa canônico; `suggested_words` só com sinal lexical. | recall 0,83 · precisão 0,83 no conjunto anotado. |
| 01/12/2026 | A.4 · `review_semantic.txt` (avaliador semântico da revisão oral) | Reescrito: input explicitado como JSON (`card.prompt_cue_pt`, `card.target_sentence`, `answer.verbatim`, `answer.speech_onset_ms`, `answer.fillers`); paráfrase natural conta quando preserva a estrutura/colocação; `deviations` ≤ 6 com `type` do enum do schema, `quote` literal e `expected` mínima; `suggested_rating_without_capt` é só dica; `reason_pt` factual; proibição explícita de julgar pronúncia/acento/fluência/áudio. | Sem eval de prompts nesta tarefa; validação pelo schema, pela rubrica e por 201 testes offline. |
| 01/12/2026 | A.10 · `reinjection_detector.txt` (novo; detector de uso espontâneo) | Prompt próprio do detector pós-turno: input fixo (`learner_turn`, `tutor_turn`, `targets`, `transcript_source`); `tutor_turn` nunca é evidência; `evidence_quote` literal (≤ 40 palavras); `fluent` só sem auto-reparo/hesitação; pontuação ignorada quando a fonte é o diálogo; uma resposta por alvo e só o JSON. | Sem eval de prompts; 60 testes offline com `FakeRouter`; recall e precisão do detector não medidos. |
| 01/12/2026 | A.3 · `synthesizer.txt` (v2 multimodal) | Bloco canónico **inalterado**: a v2 usa o A.3 + `MULTIMODAL_ADDENDUM` (regras 16–20) em `app/ext/insights/synthesizer.py`, com `prompt_sha256_v2` no relatório; a revisão completa do A.3 está proposta e aguarda decisão humana + `roadmap_sync --write`. | Gates v2 *offline* com fixtures *hand-authored*: recall sintático 1,00 · precisão fonética 1,00 · controle nativo 0 achados; sem eval do modelo (live pendente). |
| 01/12/2026 | A.5 · `planner.txt` (planejador diário, T7.1) | Bloco canónico **inalterado**; o planejador passou a usá-lo com um payload JSON fechado (slots e opções fixados pelo código, `why_pt` 15–400 chars, proibição de criar atividade/alterar minutos/pilar) e fallback determinístico. O prompt v2 proposto em §7 T7.1 não foi aplicado (exigiria decisão humana + `roadmap_sync --write`). | Sem eval de prompt; 6 testes offline do caminho A.5 com `FakeRouter` + fallback determinístico (51 testes da T7.1); A.5 live não medido. |
| 01/12/2026 | A.6 · `cefr_auditor.txt` (T7.2/T8.2) | Bloco canónico **inalterado**; passou a ser usado com dois addenda em código — semanal (snapshot: 5 bandas ancoradas em citações verbatim, `insufficient` quando a semana não sustenta veredito) e mensal (painel de N examinadores + chamada de juiz separada, plano das 4 semanas). A revisão canónica do A.6 (T8.2, 6.3) fica proposta. | Sem eval de prompt live; harness offline: 100 testes do snapshot + 47 da auditoria (gate de citação/estrutura, recusas). Concordância examinador humano × painel: **não medida** (§R4.8/§R4.9). |

Nenhum prompt canónico mudou nas ondas 7–8 (os blocos `content/prompts/*.txt` ficaram byte-idênticos: `git log --oneline 0d411831..origin/main -- content/prompts/` não devolve commits e a onda 8 não tocou `content/`); as mudanças efetivas são de **uso** — A.5 no planejador diário e A.6 no snapshot semanal e na auditoria mensal, ambas com payload/addenda em código. Ficaram fora do Apêndice A: o roteiro do episódio (A.11 proposto, constante em `integrations/episode/script.py`), o dossiê (determinístico, sem LLM) e o prompt de juiz (addendum do A.6). O prefixo/cauda do tutor e o A.3 continuam como estavam.
<!-- END:R4.5 -->

<!-- BEGIN:R4.6 -->
**R4.6 · Checklist das armadilhas e calibração do FSRS** *(T8.1, T9.1)*

**Estado (02/12/2026): verificado por `python eval/e2e/traps_check.py` (exit 0; 5 PASS + 1 pendente
humano), que também corre no gate como `test_the_k2_traps_checklist_passes_offline`. Qualquer regressão de
código faz o script sair 1.**

| # | Armadilha (K2 §5) | Estado | Evidência (comando + observado) |
| :-: | :-- | :--: | :-- |
| 1 | Zero modelos OpenAI legados | PASS | `config/providers.yaml` declara `forbidden_models` com 7 ids; scan de **1 434 ficheiros de runtime** (`backend`, `services`, `packages`, `frontend`, `config`, `content`, `scripts`) → **0 ocorrências**; áudio em uso: `assemblyai-stt-3-7`, `gpt-realtime-2.1`, `sonic-3.6`, `eleven_v4_turbo`. |
| 2 | OpenRouter só para LLM de texto | PASS | `voice_fast`/`voice_nuance`/`diagnostic_frontier` → openrouter; `realtime` → openai; STT/TTS/CAPT → deepgram/assemblyai/cartesia/elevenlabs/azure-speech; `openrouter_adapter.py` (166 linhas) só cobre chat/responses, sem `/audio/*`. |
| 3 | VAD local antes do STT pago | PASS | `services/voice-engine`: `mic → Transport → VAD → STT` (`adapters.py`); `VADGate` constrói `SileroVAD` local (ONNX, nunca cobrado) por omissão; knobs canónicos `EP_VAD_THRESHOLD=0,5` · `EP_VAD_PREROLL_FRAMES=4` · `EP_VAD_MIN_SPEECH_FRAMES=3`. |
| 4 | Prosódia Azure só en-US; timestamps nunca do gpt-live-transcribe | PASS | `capt_primary`: `prosody=true`, `prosody_locale=en-US` (ADR-019); `capt/azure.py` pina o passe de prosódia en-US; **0 referências de runtime** a `gpt-live-transcribe`; `insights/evidence.py` lê `transcript_verbatim` e os tempos de palavra vêm do verbatim (assemblyai `start_ms`/`end_ms`). |
| 5 | Hash do prefixo estável (KV cache) | PASS | `sha256(content/prompts/tutor_core.txt)` = `606e673f685df6f3…`; duas sessões com persona/cenário/objetivo diferentes → mesmo `prefix_sha256`; injetar `[HIDDEN_TARGETS]` não muda o hash e o alvo só aparece na cauda (repetido no passo 7 do E2E). |
| 6 | H3/H4 (fricção humana semanal) ativos | PENDENTE (humano) | O suporte está ativo: calendário humano no planejador (`planner/config.py`, 4 dias/semana, `[3,4,5,6]`) e rotas `/api/ext/human` + `/api/ext/dossier` (T7.5). A rotina não começou: §8 H3/H4 com 4 itens desmarcados e §R7 vazia — sem números inventados. |

**Ciclo fechado E2E (02/12/2026, offline):** `python eval/e2e/run_closed_loop.py` →
`[closed_loop] steps=9 ok=True` + `[word_game_loop] steps=6 ok=True` e as duas **âncoras**: o mesmo
`utterance_id` atravessa evidência→insight→review→FSRS (`cited_in_insight=true` e
`review_log_utterance_id` igual) e o uso espontâneo move o card usado enquanto o não usado mantém o
`due_at` e continua vencido. A suíte roda dentro do gate em `test_e2e_closed_loop.py` (5 testes) e o
`--live` recusa limpo sem chaves/gravações (ADR-049).

**Calibração do FSRS (T8.1, offline e sintética):**

- **Limiar efetivo de otimização:** o job dispara em **512** revisões inter-dias
  (`flags.yaml['srs'].optimizer_min_reviews`), mas o `Optimizer` do py-fsrs exige 512 no seu lote de
  treino; com a validação temporal a reservar os últimos 20 %, o primeiro ajuste real só é possível com
  **640** revisões inter-dias (512 de treino + 128 de validação). Entre 512 e 640 o status é
  `insufficient_training_data` ("não medido", nada é gravado) — dentro da faixa 512–1 000 do K2. Depois
  da primeira versão, o gate é `ceil(n_anterior × 1,2)` (`optimizer_reoptimize_growth`).
- **Split e custo:** 512 inter-dias → 410 treino + 102 validação; 640 → 512 + 128; 768 → 614 + 154. A
  avaliação (dois replays: candidato e ativo) custa ~4–9 ms para 512–800 revisões.
- **Log-loss de validação dos pesos padrão** (conjuntos sintéticos, padrão de notas `(3,3,2,3,1)` e
  revisões em 0/2/5/9/14 dias): **3,747103**; conjunto todo-`Good`: **0,018475** — a escala da BCE
  depende da calibração real do aluno.
- **Guarda de ativação (BCE só em revisões inter-dias, `<` estrito):** candidato com peso[2] = 12,0
  (estabilidade inicial do Good; padrão 2,3065) mede **3,989822** contra 3,747103 dos padrões →
  rejeitado, sem ativação; toda tentativa medida fica no histórico (`is_active=false`).
- **Fallback no venv:** o extra `fsrs[optimizer]` (torch/pandas/tqdm) **não está instalado**; o caminho
  de ajuste real da lib não foi exercitado e o status é `optimizer_unavailable` (pesos padrão mantidos,
  `measured=false`, nada persistido). O grep das armadilhas do K2 §5 foi feito na T9.1 (tabela acima); a
  calibração com dados reais continua pendente; o reagendamento dos cards existentes foi implementado na
  issue #19/ADR-066 e também não foi exercitado com pesos reais.

**A medir com dados reais (primeira versão ativa):** log-loss do ajuste real da lib vs. padrões no
held-out do aluno; taxa de promoções/rejeições por preset (`spoken` e `words`); retenção real vs. alvo no
painel da T8.2; efeito no volume de revisões; e o efeito real do reagendamento sob os pesos novos
(implementado na issue #19/ADR-066, não medido).
<!-- END:R4.6 -->

<!-- BEGIN:R4.7 -->
**R4.7 · Minigame de palavras: qualidade dos distratores, calibração do tempo e (upgrade) pronúncia** *(T4.6, T6.5)*

**Medições determinísticas (01/12/2026, sem dados de aluno):**

- **Posição da resposta certa:** 1 000 sorteios com semente derivada de `(sessão, palavra, etapa, tentativa)` → contagem `[269, 245, 232, 254]` e χ² = 2,904 (df = 3; crítico 16,27 a p = 0,001) numa execução; a execução registada na tarefa deu `[242, 271, 230, 257]` e χ² = 3,816. O `session_id` varia por execução, por isso a contagem varia; a hipótese de uniformidade fica aceita nas duas.
- **Custo do seletor:** banco de 800 palavras com estado FSRS e 50 aparições → média **2,397 ms**, p95 2,942 ms, máximo 3,771 ms por item em 200 sorteios (a execução da tarefa: 1,840/1,982/2,242 ms), contra orçamento de 100 ms.
- **Fronteiras da rubrica:** margem de 1 ms entre `easy` e `good` (`listen_rt ≤ 1,5 s`) e entre `good` e `hard` (`listen_rt > 4,0 s`, `translate_rt > 5,0 s`); `replays ≥ 2` domina `easy` porque `hard` vem antes na precedência. Os valores vêm do YAML e podem ser recalibrados sem tocar em código.
- **Áudio:** 4 vozes/sotaques e 8 clipes por palavra (4 × 1,0/0,75), voz sorteada por aparição; uma segunda chamada não gera áudio novo (0 chamadas ao provedor) — o custo marginal é o enriquecimento da T3.6 mais uma síntese.

**A medir com dados reais (primeira semana de uso):** tempos médios por etapa e faixa (`ep.word_game_answers.rt_ms` × faixa de `words.fsrs_state_json->>'stability'`), taxa de acerto por etapa e faixa, distratores reportados (`reported_ambiguous` por `kind`/`step`) e calibração da rubrica (se > 40% dos acertos caírem em `hard` por tempo, os limiares do YAML estão apertados para este aluno). Todas as colunas já existem na §3.5; nenhum número foi inventado.

**Pronúncia da palavra isolada (T6.5, ADR-012/ADR-035) — não medido.** Amostras = pares mínimos do banco,
com e sem erro deliberado; métrica = precisão por palavra (flags corretas / flags), com *recall* e
concordância reportados; gate = `word_game.pronunciation.min_word_precision_to_affect` (0,80).
`eval/eval_word_pron.py --dry-run` reproduz "not measured": **0 amostras** no manifesto de palavras (as
gravações são bloqueio humano, como na H1) e `--live` não arranca sem `AZURE_SPEECH_KEY`. `affects_rating`
continua `false` e a ADR-012 continua proposto; o `rt_ms` da etapa não entra nas estatísticas do jogo nem
no ranking. A tela da etapa 3 só aparece com as duas flags ligadas e após a tradução certa (T6.5).

**Ondas 7–8 (01/12/2026): nenhuma mudança nesta medição.** O minigame e a etapa 3 não foram tocados;
`affects_rating` continua `false`, a ADR-012 continua `proposto` e a precisão por palavra continua **não
medida** (0 amostras; `eval/eval_word_pron.py --dry-run` → `SKIP`/"not measured"). O replay das faixas do
banco de palavras no painel (T8.2) é leitura de `ep.word_review_logs` com o scheduler FSRS-6 e não altera
esta medição nem o ranking.
<!-- END:R4.7 -->

<!-- BEGIN:R4.8 -->
**R4.8 · Rubrica CEFR semanal: concordância com o examinador humano** *(T7.2, T8.2)*

**Estado (01/12/2026): não medido.** O *harness* está testado offline (100 testes da T7.2), mas a
concordância banda a banda depende das gravações da H1 e de um perfil LLM com chave; o Speechace segue
bloqueado (ADR-020) e sem ele o `source='speechace'` só foi exercitado com payloads persistidos. O que os
testes provam é o gate de citação (banda sem âncora é descartada e a semana não grava) e as recusas
honestas (`no_learner_evidence`/`insufficient_evidence`) — nunca uma banda inventada.

**Quando houver áudio:** rodar `python -m app.ext.cefr snapshot --user-id <você>` por 3 semanas e comparar
as bandas com a auditoria mensal da T8.2 (painel A.6 + juiz). Gate proposto: nenhuma banda divergindo mais
de 1 nível do juiz e **100 %** das bandas com citação ancorada.

**Onda 9 (02/12/2026): continua não medido.** As gravações H1/H6 não existem, a rotina H2/H3/H4 não começou
(§R7 vazia) e não há chave LLM; o E2E da T9.1 prova o **ciclo fechado**, não a concordância com examinador
humano. O gate proposto acima não mudou e nenhum número foi inventado.
<!-- END:R4.8 -->

<!-- BEGIN:R4.9 -->
**R4.9 · Auditoria CEFR mensal: concordância examinador humano × painel A.6** *(T8.2)*

**Estado (01/12/2026): não medido.** O *harness* está testado offline (47 testes da auditoria + 31 do
painel): evidência de até 3 gravações, painel + juiz, citação ancorada obrigatória, recusa explícita e
idempotência mensal (`<!-- cefr-audit: YYYY-MM -->`). Faltam as gravações da H1/H6 e um perfil LLM com
chave; sem chave o job sai `SKIP` honesto (`no_provider_key`) e o `FakeRouter` nunca gera auditoria
fabricada.

**Gate proposto quando houver áudio:** nenhuma banda final divergindo mais de 1 banda do examinador humano
e **100 %** das bandas finais com citação ancorada; rodar `python -m app.ext.cefr.audit run --month
AAAA-MM` por 3 meses e comparar com a sessão com tutor CELTA/DELTA (H4). O painel default é 1 examinador +
juiz; `panel_profiles` aceita N perfis sem mudança de código.

**Onda 9 (02/12/2026): continua não medido.** O painel/auditoria não correu com provedor real (sem chave);
H1/H6 e H4 (tutor CELTA/DELTA) são bloqueios humanos e a rotina ainda não começou. A T9.1 não mede
concordância CEFR — o E2E cobre o ciclo conversa→cards→revisão→FSRS, não o veredito do examinador. Nenhum
número foi inventado.
<!-- END:R4.9 -->

## R5. Registro de execução

*Exclusivo do orquestrador. Uma linha por tarefa concluída (§6.4).*

<!-- BEGIN:R5 -->
| Tarefa | PR | Data | Evidência (resumo) | Desvios e pendências |
| :-- | :-- | :-- | :-- | :-- |
| T0.1 | — | 01/12/2026 | §R1 com **95 premissas** (68 ✅ · 13 ⚠️ · 14 ❌), todas com URL primária e data; ids e preços corrigidos no bloco `providers.yaml` (ADR-013); base confirmada (`artcc/freelingo`). | Speechace inverificável (ADR-020); preços do Azure PA e da Cartesia não publicados; benchmarks de terceiros marcados "não verificável". |
| T0.2 | #1 | 01/12/2026 | Fork com `upstream = artcc/freelingo`, `main` com o código do FreeLingo + `ROADMAP.md`; §R2 com estrutura, fluxo `/ws/conversation`, SM-2, PK inteira (ADR-014), costuras e divergências; §R6 com os comandos de dev. | `docker compose up` não verificável nesta máquina (sem Docker); validado em SQLite + modo offline. |
| T0.4 | — | 01/12/2026 | `pb_en.yaml` 8/8 chaves canônicas com 48 exemplos e 24 `pattern_keys`; 3 protocolos; 42 pares mínimos; 24 cenários; 8 personas; 5 JSON Schemas + exemplos; 187 citações K1/K2; `lint_content.py` com 12 mutações detetadas. | Sem desvio nos blocos canônicos. |
| T1.1 | #1 | 01/12/2026 | `roadmap_sync.py` (16 artefatos canônicos, `--check` com allowlist de `.md`), 5 JSON Schemas + modelos Pydantic/TS gerados, barramento de eventos com idempotência/retry/DLQ, esqueletos de API e workers, CI (contratos, backend, frontend, segredos, commit convencional) e `THIRD_PARTY_NOTICES.txt`. | Modelos Pydantic/TS gerados por script; `lint_content` no CI passa a obrigatório (já está no job de contratos). |
| T2.1 | — | 01/12/2026 | Adaptadores OpenRouter (`session_id` sticky, `preferred_max_latency`, sem `provider.order`, SSE) e OpenAI (`/responses`, `/embeddings`, `/realtime/client_secrets`); `structured()` valida e faz 1 retry; custo dos preços do `providers.yaml`; 28 testes `respx`. | Cache hit de 15 turnos não medido (sem chave); `jsonschema` a declarar no `pyproject` do pacote. |
| T2.3 | — | 01/12/2026 | `record_usage`, spans por turno (p50/p95 por modo), teto mensal com alerta em 80% e bloqueio dos opcionais em 100% (lite continua), `GET /api/ext/usage` e `scripts/usage_report.py`; 39 testes. | `provider_usage` sem `user_id`: o recorte por usuário junta `session_id`; `POST /internal/usage` é da linha T3.3. |
| T3.2 | — | 01/12/2026 | `srs/` (scheduler, cards, queue, service, migration) sobre py-fsrs 6.3.4; logs append-only em UTC; fuzz determinístico; Good×5 = 10 min → 2 d → 11 d → 46 d → 163 d; 116 testes. | SM-2 desativado nos cards `ep` (ADR-016); rotas de revisão ficam na T4.3; trigger append-only entra na migração `ep_*`. |
| T3.4 | — | 01/12/2026 | `tts/` com cache por `sha256(texto, voz, velocidade, modelo)`, MinIO + URLs assinadas, MP3/WAV, 12 clipes por card (alvo + 3 registros × 3 velocidades), ≥4 vozes HVPT, fallback de provedor e custo na telemetria; 23 testes. | Sem ids de voz nem preço de `tts_hvpt` no config (vozes descobertas via `GET /voices`); `EP_TTS_STORE` a promover para `ExtSettings`. |
| T4.1 | #6 | 01/12/2026 | Ponte Realtime **server-side** (`mode_b_realtime.py`): perfil `realtime` do `providers.yaml` (`semantic_vad`/`eagerness: auto`, sem `conversation` na sessão), chave só no worker, prompt A.1b + cauda A.2, transcrição só de exibição, diagnóstico *out-of-band* (`conversation: "none"`), fork da T4.2 por turno drenado antes de `session.ended`; seleção A↔B pelo `engine` do contexto com degradação para a cascata; 23 testes no serviço + 1 no backend. | p50 < 500 ms **não medido** (sem chave): `realtime_connect`/`first_audio_delta`/`total` gravados com `measured_from` vazio → §R4.1 "a medir". Custo do Modo B fora do ledger (`estimate_cost_usd` não preça `cost_usd_per_1m_audio`). Taxa de 16 kHz, grafia dos eventos (`response.audio.*` × `response.output_audio.*`) e `output_modalities` a confirmar na 1.ª execução real. Aviso "Modo B chega na T4.1" no frontend ficou desatualizado. |
| T4.2 | #6 | 01/12/2026 | Bifurcação em `pipelines/fork.py` (`push`/`cut` síncronos, WAV PCM16 16 kHz mono em `utterances/{user}/{session}/{utt}.wav`), `POST /internal/utterances` idempotente que emite `utterance.recorded` após o commit, worker `app/ext/verbatim/` (AssemblyAI `disfluencies: true`/`format_text: false`, update condicional a `transcript_verbatim IS NULL`, métricas de fluência, `utterance.verbatim_ready`, custo `audio_seconds`), SSE `GET /sessions/{id}/stream` (3 eventos, heartbeat, 404 de posse) e `eval/eval_verbatim.py` completo; 37 + 16 testes. | Sem gravações H1 nem chave AssemblyAI: preservação/F1 **não medidos** (§R4.3) — o `--self-check` prova só o juiz. SSE só no processo que publica (barramento in-process; ponte Redis pendente → ADR-027). Limiares de métrica 1 000/300 ms ainda em constantes de módulo. |
| T4.3 | #6 | 01/12/2026 | Fila de revisão oral v1: `grading/semantic.py` (A.4 via `structured()`, schema `review_result` validado localmente, tabela `fallback_without_capt` lida do YAML, nota FSRS 1–4 e razão em PT), `api/reviews.py` (`GET /reviews/due` só com a pista e contadores; `POST /reviews/{card_id}` multipart → take em `takes/`, verbatim, reveal com alvo/registos/áudio 0,75x–1,0x; override com `is_override`), `frontend/src/features/review/` com *speech onset* e atalhos; 201 testes backend + 29 vitest. | Sem Playwright (dependência não aprovada). Transcrição vem da rota STT existente (`POST /api/stt`); sem verbatim a rota responde 503 e não grava. Cards `proposed` são filtrados na rota; correção de raiz (`srs/queue.py`) pendente da T3.2. Sem CAPT na v1. `PATCH /cards/{id}` é da T4.4. |
| T4.4 | #6 | 01/12/2026 | Relatório da sessão (citações literais + player assinado, colocações em 3 registos, nota pragmática, 4 métricas de fluência, `suggested_words` só após "Adicionar ao banco") e tela "Hoje" v1 (fila, atividades com o "porquê", barra 25/25/25/25 e tolerância lidas do payload, sequência); `PATCH /cards/{id}` (`proposed→active`, editar sem agendar, `→archived`, 409/404/422) e `GET /sessions/{id}/insights`; 43 testes backend + 24 vitest. | `GET /sessions/{id}/insights` mora em `api/reviews.py`, não em `api/sessions.py`. "Hoje" consome `plan/today` (T7.1) e a fila da T4.3; sem plano mostra "ainda não disponível". Páginas de rota/navegação são costura do orquestrador. `PATCH /cards/{id}` não publica evento. |
| T4.5 | #6 | 01/12/2026 | `app/ext/reinjection/`: seleção de 3–5 alvos vencidos/fracos por `error_nodes` (1 por nó, respeitando `mastered_threshold`), injeção só na cauda com `prefix_sha256` inalterado e prefixo = `tutor_core.txt`, detector pós-turno de uma chamada com schema de `enum` fechado e quote literal (`spontaneous_live` 4/3), E2E em que o alvo usado avança e o não usado continua vencido, modo palavra opcional na faixa "consolidando" com preset `words`; 60 testes. | Alvos escondidos só de cards ligados a `error_nodes`. **Não verificado**: eval do tutor criando a situação (a T2.4 não tem caso de reinjeção). O detector roda em `POST /turns` sobre o diálogo (`low_confidence`); o gancho em `utterance.verbatim_ready` fica para o worker. Uma revisão por alvo por sessão. `word_review_logs` sem sessão de origem durável; a revisão de palavra não publica `review.logged`. |
| T4.6 | #6 | 01/12/2026 | Minigame ponta a ponta (`words/{selection,audio,game,rating,ranking}.py`, rotas `/word-game/{sessions,next,answers,sessions/{id}/end,ambiguous}` + `/words/ranking`, `frontend/src/features/words/`): fila erros→vencidas→novas→livre com `min_gap` 3 e amostra de 5%, gabarito só no servidor, posição da resposta uniforme (χ² abaixo do crítico), rubrica do YAML → FSRS preset `words`, áudio HVPT em 4 vozes cache-aware, seletor ~2,4 ms/item; 89 testes backend + 30 vitest. | `words_audio` entra em `workers/__main__.py` (costura). `/words/ranking` vive em `api/word_game.py`. "Opção ambígua" marca `validated=false` (nada é apagado). `/next` re-assina o áudio a cada rodada (cache hit). Sem E2E com JWT real (a dependência da T3.3 responde 501) e Playwright fica para a T9.1. Pronúncia desligada (T6.5). Prioridade estrita na fila. |
| T5.1 | #11 | 01/12/2026 | `app/ext/capt/` completo: `azure.py` (REST de áudio curto com `Pronunciation-Assessment` em base64 — Granularity=Phoneme, PhonemeAlphabet=IPA, Dimension=Comprehensive, EnableMiscue, EnableProsodyAssessment, NBestPhonemeCount=5 — segmentação a 30 s, passes de locale ADR-019 en-GB+en-US, adaptador SDK opcional por *lazy import*, gate do tier F0/S0 e uma linha `provider_usage` por requisição); `normalize.py` (payload → `acoustic_evidence` validado contra o modelo gerado, offsets por segmento, scores ponderados por duração); `taxonomy_map.py` (fonema→taxonomia PB pelas regras de `pb_en.yaml`/`keys.yaml`, sem valor inventado); `sync_takes.py` (`evaluate_take` síncrono, **800 ms p50** com transporte falso e SLA de 2 s testado); `worker.py` (`utterance.verbatim_ready` → `azure_capt_json` → `utterance.capt_ready` depois do commit, idempotente por `azure_capt_json IS NULL`, `ReferenceText` = verbatim); grupo `capt` no seam de `workers/__main__.py`; `eval/eval_capt.py` completo (dry-run, `--findings/--latencies`, `--live` com recusa de orçamento, relatório em `eval/reports/`). **83 testes novos**; suíte `backend/tests_ext` 1126 passed / 6 skipped no corte; ruff/mypy/roadmap_sync/validate_schemas verdes. | Avaliação live não executada: sem chave Azure e sem gravações H1 (gate `SKIP`, nunca "0%"); p50 real e preço efetivo do add-on de prosódia a medir na §R4.4. Adaptador SDK só no *lazy import*/fallback. Prosódia só em en-US (ADR-019): segundo passe *best-effort*, falha → `fallback_without_capt`. `prosody_confidence=0,75`, `mispronunciation_accuracy=60` e `max_segment_s=30` continuam constantes de módulo (proposta de `flags.yaml['capt']` não aplicada). `EP_CAPT_ARCHIVE_HOURS` (nome suspeito) é o override do tier grátis até revisão. |
| T5.2 | #11 | 01/12/2026 | `app/ext/capt/speechace.py` (2112 linhas): clientes `score/text` (multipart `text` + `user_audio_file`, `include_fluency=1`, `include_intonation=1`) e `score/speech` (sem referência), roteamento 20 s/fim de sessão, normalização no **mesmo** `acoustic_evidence` da T5.1 validada pelo modelo gerado + `cefr_score`, `articulation_rate`, `mean_length_run`, `all_pause_list` (unidade de 10 ms), `stress_score` e `pitch_range`, gate `ultra`-only e teto mensal antes de qualquer chamada paga, uma linha `provider_usage` por requisição (`units_15s`, `cost_usd=0` do plano fixo), erros tipados, persistência idempotente em `speechace_json`/colunas de fluência e o caminho de avaliação/comparativo da §R4.4 (worksheet *paste-ready* + CLI). **90 testes novos**; suíte 1216 passed / 6 skipped. | Avaliação live não executada: sem `SPEECHACE_API_KEY` e sem gravações H1 (gate `SKIP`, nunca "0%"). O *shape* dos payloads é inverificável (§R1/ADR-020): o normalizador usa acessores tolerantes e nunca inventa valor. `articulation_rate`/`mean_length_run` não cabem no `acoustic_evidence` (schema canónico intocado): vão para `ep.utterances` + `speechace_json`. Sem worker/evento novo: o seam é `evaluate()`/`persist_speechace()` para a T6.3. Comparativo §R4.4 fica `undetermined` até haver os dois relatórios. |
| T5.3 | #11 | 01/12/2026 | `services/voice-engine/voice_engine/flows/`: máquina de estados pura do 4/3/2 e do 3/2/1 lendo `content/protocols/four_three_two.yaml` (tema + 3 recortes intercalados → 3–5 chunks → 4 min → 2–3 correções de autorreparo tiradas do verbatim da rodada 1 via `llm_router` → 3 min → 2 min → rubrica); sinais de 60/30/10 s e tutor mudo durante a entrega; métricas por rodada com as definições canónicas da T4.2 e comparação 4→3→2; `engine.py` decide auto/cascade/realtime com as regras de fallback da T4.1; `runtime.py` liga a máquina ao fork T4.2 (1 turno cortado por entrega), à voz/canal de dados da sala (`ep.432`) e a `POST /internal/sessions/{id}/end` (`session.ended` com `kind=four_three_two`); adaptador declarativo Pipecat Flows com *lazy import* (`pipecat.flows` ≥1.5, fallback `pipecat_flows`); `app.py` passou a montar o protocolo na cascata; `frontend/src/features/fluency-432/` (29 vitest). `pytest services/voice-engine` **189 passed** (52 novos); backend intocado. | `RoundVerbatim` de produção precisava da rota interna `GET /internal/sessions/{id}/utterances/{turn_index}` — entregue no follow-up e agora na §3.7. Página/rota Next e item de navegação são costura do orquestrador (feature exportada). `livekit-client` não é dependência do repo: o canal `ep.432` é uma porta (`subscribeRounds`). Rounds/correções/sinais/engine vivem no YAML do protocolo + `EP_FOUR_THREE_TWO_*`; a proposta de bloco `flags.yaml` não foi aplicada. |
| T6.1 | #12 | 01/12/2026 | `api/takes.py`: `GET /takes/{card_id}` (card + 3 registos com áudio-guia 0,75x/1,0x/1,15x do cache T3.4 + histórico com melhor nota + tentativa de prática), `POST /takes` (multipart → `sync_takes.evaluate_take` síncrono, 1 requisição por passe, sem bus/worker) e `GET /takes/{card}/history`; frase auditada com marcas âmbar 70–79 / vermelho <70, IPA esperado × ouvido e dica PB de `pb_en.yaml`; progressão 0,75x→1,0x em ≥80 (1,15x nunca automático); teto 5–8 repetições por tentativa (`shadowing.yaml` + `review_rubric.on_again_or_hard.max_reps_per_passage`) com 409 na 9.ª; `Idempotency-Key` devolve o take original sem pagar Azure de novo; áudio em `takes/{card}/{take}.wav` + sidecars JSON `takes/{card}/{take}.json` e `takes/{card}/index.json` (**sem tabela nova**, ADR-031). Frontend: `features/studio/` + `features/_shared/audio/` (recorder/player/level-meter/waveform/speed, mobile-first). **84 testes** em `tests_ext/test_takes.py` (suíte 1210 passed / 6 skipped) e **52 vitest**. Atribuição MIT no bloco [13] do `THIRD_PARTY_NOTICES.txt`. | Avaliação live do take pendente: sem chave Azure e sem gravações H1; p50 real a medir na §R4.4 (offline <2 s com transporte falso de 400 ms/requisição). Playwright não aprovado (testes vitest). A página que monta o estúdio é costura do orquestrador; o componente e o seam de Again/Hard (`shouldOpenTakeStudio`) estão prontos. Recorder da T4.3 duplicado em `_shared/audio` por posse (consolidação futura registada). Velocidades-guia vêm de `tts_reference.params.speeds`; o rubric declara só 0,75/1,0. |
| T6.2 | #12 | 01/12/2026 | `app/ext/grading/rubric.py`: avaliador da rubrica canónica §3.6 — tabela CAPT completa (`again/hard/easy/good` na `precedence` do YAML, `default` quando nenhuma regra fecha) combinando `review_result` + `accuracy` + `prosody` + latência + *fillers*, nota FSRS 1–4 e justificativa curta em PT montada só com os factos que fecharam a regra; `api/reviews.py` integra a tabela na rota da revisão (seam `set_capt_assessor` sobre `sync_takes.evaluate_take` da T5.1, sem alterar o caminho T4.3); `fallback_without_capt` com motivo registado (`capt_error.code` + `rubric.fallback_reason`) quando a prosódia não existe (ADR-019) ou o Azure falha; *override* manual preservado; `pron_score`/`prosody_score`/`fluency_score`/`recall_latency_ms`/`heard_ipa` gravados pelo escritor único da T3.2; gatilho `open_studio` (Again/Hard) e blocos `fsrs_on_good`/`fsrs_on_easy` lidos do YAML. **167 testes novos** (153 de unidade + 14 de integração); suíte 1293 passed / 6 skipped. | Nenhuma chamada Azure real (sem `AZURE_SPEECH_KEY`). A fiação de produção (`set_capt_assessor(rubric.sync_takes_assessor())` no *startup*) fica para o orquestrador: testes cobrem os dois caminhos, mas a rota em produção continua a T4.3 até essa linha existir. `spontaneous_live_correct` (segunda perna do `easy`) só terá produtor na T4.5. Definições dos factos derivados ficam em código (ADR-032). `rubric_table`/`open_studio` são campos aditivos da resposta (§3.7). |
| T6.3 | #12 | 01/12/2026 | Sintetizador v2 multimodal em `app/ext/insights/`: `acoustic.py` (leitura validada de `azure_capt_json`/`speechace_json`/`local_capt_json` contra `acoustic_evidence.json`, engines pelo perfil de orçamento, índice por `utterance_id`+palavra+taxonomia, `pattern_key` só se declarada em `pb_en.yaml`); `mastery.py` (`ewma_mastery` bidirecional por revisões e uso espontâneo com pesos por modo, watermark em `ep.session_insights.created_at`, limiar canónico de reinjeção); evidência v2 = verbatim literal + `acoustic_evidence` + 4 métricas de fluência + top-10 nós + movimento de mastery; revisão do prompt A.3 como `MULTIMODAL_ADDENDUM` em código até à revisão canónica; validador que **só** mantém `pronunciation_finding` copiado de um desvio medido (utterance + palavra + taxonomia + par IPA + score + engine) e ancora também `error_patterns` acústicos e atividade `minimal_pairs`/`shadowing` ligada ao card fonético; worker v2 no grupo `insights_v2` consumindo `session.audit_complete` e persistindo `(session_id, version=2)` sem apagar a v1; `eval/eval_synthesizer.py` com gates v2 e "not measured" honesto; fixtures `phonetic_standup`/`native_control`. **60 testes novos**; suíte 1186 passed / 6 skipped; offline: v1 0,83/0,83 (inalterado), v2 recall sintático 1,00, precisão fonética 1,00, controle nativo 0 achados. | O produtor de `session.audit_complete` **não existia no corte** (o `audit_tracker` entrou como T6.4b no mesmo PR). O bloco A.3 canónico ficou intocado e o v2 usa addendum em código; `content/prompts/synthesizer.txt` e `flags.insights.version=1` só mudam com revisão humana. Números v2 são do *harness* com fixtures *hand-authored* (medem o validador, não o modelo); live exige chaves + H1 e o `--live` de v2 ainda não existe. `acoustic_max_deviations` é lido de `limits` mas o caminho de produção não o preenche (override inerte; flag não aplicada). `mastered_threshold` canónico continua `reinjection.mastered_threshold`. |
| T6.4 | #12 | 01/12/2026 | `api/drills.py`: router `/api/ext/drills` com 6 rotas — **shadowing** (trecho de 60–90 s validado contra `content/protocols/shadowing.yaml`, legenda por frase, áudio de referência T3.4 nas 3 velocidades, teto de 5–8 repetições vindo do YAML, última tentativa gravada em `takes/` e comparada via `evaluate_take` da T5.1 com ProsodyScore + contorno + pausas + ritmo, sessão 10–15 min) e **pares mínimos** (ABX com ≥4 vozes/sotaques do `tts_hvpt`, página priorizada pelo `ewma_mastery` mais fraco de `ep.error_nodes`, produção do lado A graduada pelo CAPT síncrono da T5.1, tudo indicativo); `GET /drills/shadowing/excerpts` descobre os trechos sem pagar TTS; invariante testada: **nenhuma rota escreve o placar global** (13 tabelas comparadas antes/depois e `counts_in_scoreboard:false` em toda resposta). `services/capt-local/`: serviço FastAPI opcional atrás de `capt_local` com o transplante MIT do alinhador CTC + GOP (`align.py`/`gop.py`, numpy puro, CPU), evidência no formato canónico (`engine:"local"`, sem prosódia/taxonomia), `GET /health` honesto, 49 testes offline em quadros sintéticos. `frontend/src/features/drills/` (menu + shadowing + ABX, 40 vitest). **71 testes** em `test_drills.py`; suíte 1197 passed / 6 skipped. Atribuição MIT no bloco [14]. | Sem chamada Azure real e sem áudio real no `capt-local` (pesos/torch/espeak-ng ausentes: `/health` reporta `ready:false` com o motivo). O `capt-local` **não está conectado ao backend** (costura de deployment; `capt_local=false` nos três perfis; `EP_CAPT_LOCAL_URL` documentado em §3.9). Playwright não aprovado (vitest/RTL). Rota/página Next não criada porque o checkout não traz `frontend/messages/`; navegação é costura do orquestrador. `WORDS_PER_MINUTE=150`, `PAIR_LIMIT=8/12` e `MAX_AUDIO_BYTES=20 MB` continuam constantes de módulo. |
| T6.4b | #12 | 01/12/2026 | `app/ext/audit/tracker.py` (grupo `audit_tracker` no seam de `workers/__main__.py`) consome `session.ended`, lê os turnos `learner` de `ep.utterances` e espera `transcript_verbatim` de todos (+ `azure_capt_json` quando o perfil paga `capt_primary`) relendo as linhas a cada `EP_SESSION_AUDIT_POLL_S` (2 s), ou fecha ao fim de `EP_SESSION_AUDIT_TIMEOUT_S` (90 s ancorados em `ended_at`); grava `ep.voice_sessions.audit_status` (`complete`/`partial`/`timeout`) com update condicional a `pending` e publica `session.audit_complete` `{session_id, status}` **depois do commit** — único produtor do gatilho da v2 (ADR-030); zero turnos de aluno fecha `complete` imediato; reentrega re-anuncia o status persistido e o barramento deduplica. **25 testes** em `tests_ext/test_audit_tracker.py`, incluindo tracker→bus→`insights_v2` persistindo `version=2`. | Sem migração (`audit_status` já existia na §3.5) e sem contrato novo. O grupo consome **só** `session.ended` (lê as linhas commitadas, não os eventos de prontidão) — os consumers de `events.yaml` foram corrigidos nesta PR. Pendências de deployment: ponte Redis→bus local (ADR-027), incluir `audit_tracker` no `--groups`, mover o publish de `session.ended` para depois do commit (T3.3) e documentar as 2 env vars no `.env.example` (hoje só em `settings.py` e na §3.9). |
| T6.5 | #12 | 01/12/2026 | Etapa 3 opcional atrás de `word_game.pronunciation.enabled`: `backend/app/ext/words/pronounce.py` (bloco canónico com *fallbacks*; motor CAPT **plugável** por perfil — hoje `capt_primary`, o caminho `scripted` de `sync_takes.evaluate_take` com `ReferenceText` = a palavra, granularidade de fonema e IPA; resultado com IPA **esperado × ouvido** e dica PB→EN de `pb_en.yaml`; nota **indicativa** com `RATING_WRITE_ENABLED=False` a bloquear qualquer escrita FSRS mesmo com `affects_rating: true`; áudio content-addressed em `utterances/{user}/{session}/{sha}.wav` e resultado em `ep.word_game_answers` etapa `pronounce`; erro recorrente de 2 falhas propõe **uma** atividade `minimal_pairs`/`shadowing` pelo caminho `ep.activities`, deduplicada), rota `POST /api/ext/word-game/pronounce` (multipart, auth, idempotência por conteúdo, erros 403/404/409/413/422/429/502/503/504), tela `frontend/src/features/words/game/pronounce/` (WAV PCM16 16 kHz no cliente, feedback factual, integrada só após tradução certa e com as duas flags), avaliador `eval/eval_word_pron.py`. **88 testes backend** + **32 vitest**; suíte 1214 passed / 6 skipped. | **Não medido** (honesto): precisão por palavra do golden set não existe — zero gravações de palavra e `eval_word_pron.py --dry-run` → `SKIP`/"not measured"; `affects_rating` continua `false` e ADR-012 fica `proposto` (condição de viragem na ADR-035). Sem Azure real (`AZURE_SPEECH_KEY` ausente): o motor foi testado no contrato/seam. `engine` entrou no bloco canónico; `language` ficou fora de propósito (o locale canónico do plano é en-GB e duplicá-lo no YAML criaria segunda fonte de verdade). `recurrent_error_attempts=2` e `max_attempt_bytes=2 MiB` são constantes de módulo. A tela não tem E2E com JWT real (a dependência da T3.3 responde 501). |
| T7.3 | #11 | 01/12/2026 | Ponte bidirecional Anki/asbplayer em `backend/app/ext/integrations/anki/` (config, client, notes, asbplayer, service, worker) + `api/anki.py` com 6 rotas: cliente AnkiConnect v6 (httpx, handshake `version`, retry só em transporte/5xx, erros acionáveis); note type próprio `EP Spoken Card` (frente: pista em PT; verso: frase + 3 registos + IPA + dica PB + MP3 via `storeMediaFile`; campo oculto `CardId`; tags `ep::spoken`, `ep::card::<uuid>`, `ep::taxonomy::…`, `ep::pattern::…`); exportação idempotente por `ep.spoken_cards.anki_note_id` e só `status=active` (recria nota apagada, adota duplicata recusada); importação de mineração (`findNotes`+`notesInfo`) → `spoken_cards(source=mining, status=proposed)` e banco de palavras T3.6 (`source=mining`, dedup `term_norm`); revisões do Anki (`getReviewsOfCards`) → `spoken_review_logs(mode=anki_mobile)` append-only em UTC, com as 3 guardas anti-dupla-contagem (ADR-036); adapter asbplayer JSON/TSV + aliases de campo Yomitan; worker `anki_export` no `card.created`; flags `EP_ANKI_*` com fallback em `flags.yaml['anki']` (novo bloco canónico). **93 testes novos** (offline com `respx` + SQLite); suíte 1136 passed / 6 skipped; ruff/mypy/roadmap_sync/validate_schemas verdes. | Teste manual com Anki real **pendente do 👤** (máquina sem Anki nem Docker; passo a passo na §R6). A mineração entra como card `proposed` e só vira alvo escondido da T4.5 depois de ligada a um `error_node` — a extensão do seletor fica registada. `ep.spoken_cards` não tem coluna de proveniência (a nota minerada usa `anki_note_id`) e `ep.spoken_review_logs` guarda o *revlog* em `semantic_json`. Edição posterior (`PATCH /cards`) não reescreve campos da nota já exportada (proposta `updateNoteFields`). |
| T7.1 | #13 | 01/12/2026 | Planejador diário determinístico em `backend/app/ext/planner/` (config, balance, selection, llm, inputs, adherence, service): orçamento de 60 min lido de `flags.yaml['daily_plan']`, 25/25/25/25 com ±5 pp semanais e rebalanceamento dentro da tolerância, nós mais fracos por `ewma_mastery`, cards vencidos, atividades pendentes, últimos 4/3/2 (tema intercalado), calendário humano da §8 e minigame nos dias com palavras; o A.5 (`structured`, perfil `voice_fast`) só escolhe opções pré-calculadas e reescreve o "porquê" (15–400 chars), com fallback determinístico; persiste `ep.daily_plans` (`plan_json` + `adherence_json`), cria uma atividade `pending` por item e expõe `GET /plan/today`, `GET /plan/adherence` e `POST /activities/{id}/complete`; "Hoje" v2 com plano, aderência e concluir, mantendo a v1 sem plano. **51 testes backend + 10 vitest**; ruff/mypy/roadmap_sync/validate_schemas verdes. | Sem scheduler/`daily.tick`: o plano nasce no primeiro `GET /plan/today` do dia e fica imutável; dia UTC (vira às 21:00 de São Paulo); perfil `voice_fast` emprestado (não há perfil `planner`); calendário humano classificado por marcadores de prosa; rotação aplicada à chave concreta (tipo+alvo) e ao tipo quando há alternativa; itens `pending` (não `scheduled`) para a v1 continuar a mostrá-los; sem correlação sessão↔item na BD (tempo real é por pilar); A.5 live não medido (`FakeRouter`); `current_user` 501 até a costura JWT. |
| T7.2 | #13 | 01/12/2026 | `backend/app/ext/cefr/` (novo): `snapshot.py` com o job semanal `cefr_snapshot` (grupo do seam, consumidor de `weekly.tick`) que grava todas as colunas de `ep.cefr_snapshots` (5 bandas, `pb_interference_index`, `filler_rate_per_100w`, `wpm`, `mean_length_run`), idempotente por `UNIQUE (user_id, week_start)`; fonte Speechace (banda modal) quando `capt_cefr` está ligado, senão rubrica própria (Azure validado + métricas medidas + uma chamada estruturada A.6 com addendum semanal, cada banda ancorada em citação verbatim; semana sem âncoras não grava); CSV (`export_snapshots_csv`/`export_user_csv` + CLI `python -m app.ext.cefr`); `index.py` com o índice PB→EN `I = 100·Σ w_t·R_t/W` (`w_t` pela classe `detect` de `keys.yaml`, `W` = palavras da semana); `gates.py` com *mastery gates* (N demonstrações consistentes; seams no-op em `progress_service` e `routers/assessment`; `enabled=false`). **100 testes novos**; suíte 1913 passed/6 skipped; ruff/mypy/roadmap_sync/validate_schemas verdes. | Sem scheduler (callable + grupo + CLI); gates desligados por defeito; CSV por CLI nesta tarefa (`/progress/cefr.csv` na T8.2); Speechace inverificável (só payloads persistidos); medição live do LLM não executada (sem chaves/H1) — §R4.8 "não medido"; semana em UTC; `R_t` usa `recurrence_count` cumulativo e `last_seen_at` na janela (série por ocorrência semanal proposta); limiares em constantes com override em flags; import dinâmico dos modelos upstream no `gates.py`. |
| T7.4 | #13 | 01/12/2026 | Episódio diário em `backend/app/ext/integrations/episode/` (calendar, config, contracts, notes, selection, script, audio, service, worker) + `api/episode.py`: roteiro LLM *grounded* nos 10 cards vencidos + "notas do dia" (lookback 3 dias) + 1 chunk pragmático de `pragmatics.yaml`, validador de grounding com 1 reparo e fallback determinístico; 2 vozes via T3.4 e MP3 final = clipes + quadros MPEG silenciosos (pausas de repetição dentro do ficheiro, **sem ffmpeg**); custo pré-checado contra limite diário US$ 0,75 e registado (LLM em `provider_usage`); idempotente por usuário/dia pelo manifesto, proveniência em `ep.voice_sessions(kind='episode')`; worker `episode` (`daily.tick`) + `GET /episode/today`, `/download`, `POST /generate`, `GET /episode/notes` · `PUT /episode/notes`; player no "Hoje" (2 linhas, v1 intocada). **80 testes backend + 12 vitest**; suíte 1893 passed/6 skipped; ruff/mypy/roadmap_sync/validate_schemas verdes. | Sem chaves de LLM/TTS: roteiro com `FakeRouter` e áudio com `FakeTTSAdapter` — naturalidade das 2 vozes não ouvida; sem publicador de `daily.tick` (callable `generate_for_day()`/CLI); "notas do dia" aditivas em JSON no object store (sem coluna canónica; proposta de tabela registada); MP3 sem ffmpeg não validado em hardware/iOS; custo do fallback determinístico é maior (mais clipes TTS) e o batch SSML fica pendente; exige catálogo ≥ 2 vozes no perfil `tts_reference`; configuração agora canónica (§3.6) sem mudar código; `GET /episode/today` e `/download` não abrem transação. |
| T7.5 | #13 | 01/12/2026 | Dossiê para tutor humano em `backend/app/ext/integrations/dossier/` + `api/dossier.py`: 5 erros fósseis por recorrência × tempo (nós acima do `mastered_threshold` excluídos), citações literais re-verificadas contra o verbatim (inválida é descartada), até 3 trechos de áudio reais assinados, pronúncia só medida, métricas da semana, tendência de 8 semanas de `cefr_snapshots`, alvos pragmáticos, 3–5 sugestões de treino, 3 perguntas, roteiro Toastmasters 5–7 min e 5 tópicos Episoden de 7 min, privacidade explícita e export Markdown/texto/JSON; idempotente por período (cache JSON em `dossiers/{user}/{period_key}.json`, `refresh` regera) com `POST /dossier`, `GET /dossier/{period_key}` e `/export`. Conversas humanas em `backend/app/ext/integrations/human/` + `api/human.py`: `POST /human-sessions` (form/transcript/WAV, consentimento obrigatório, 422 sem ele), worker `human_ingest` (`session.ended`) com diarização AssemblyAI `speaker_labels`, fatia só a voz do aluno em WAVs, verbatim+métricas, `utterance.recorded` → CAPT → `audit_tracker` → `insights_v2`; cartões `source='human_session'` e a v1 ignora `human_upload`. **91 testes backend** (38+53) + **38 vitest**; suíte 1904 passed/6 skipped; ruff/mypy/roadmap_sync/validate_schemas verdes. | PDF não entregue (Markdown/texto/JSON; a impressão cobre o uso); sem eventos canónicos novos — reutiliza `session.ended` e `session.audit_complete` e o backend publica este último nos modos síncronos (o canonical mantém `audit_tracker` como produtor); só WAV PCM16 16 kHz no upload (m4a/mp3 exigem conversão); diarização identifica falantes, não pessoas (label declarada ou dominante; corrigir exige re-upload); schema `ep` congelado: consentimento/proveniência no sidecar JSON e dossiê no object store; tendência degrada para `insufficient_data` até haver 2 snapshots; roteiros determinísticos (sem LLM); teste manual com AssemblyAI/Azure/professor não executado; sem entrada de navegação/i18n. |
| T8.1 | #15 | 01/12/2026 | `backend/app/ext/srs/optimizer.py` (novo): otimizador FSRS-6 **pessoal** a partir dos logs append-only (`spoken` e `words`), revisões inter-dias, gate de 512 revisões (`srs.optimizer_min_reviews`) e depois +20 % (`optimizer_reoptimize_growth`); separa validação temporal (últimos 20 %) e ajusta o candidato só com o treino (`Optimizer` do extra, import preguiçoso); log-loss BCE de validação para candidato e ativo, promoção só com `<` estrito; histórico imutável em `ep.fsrs_parameters` (`params`/`log_loss`/`n_reviews`; só `is_active` muda), rollback em 1 comando (CLI `run/status/activate/rollback`), worker `fsrs_optimizer` (`weekly.tick`) e leitura do painel (`parameters_status`). **67 testes novos**; suíte 1880 passed/6 skipped; ruff/mypy/roadmap_sync/validate_schemas verdes. | Extra `fsrs[optimizer]` (torch/pandas/tqdm) **não instalado**: status `optimizer_unavailable`, pesos padrão mantidos, nenhum ajuste real/promoção/rollback com dados reais; limiar efetivo **640** (512 treino + 128 validação) e entre 512–640 o status é `insufficient_training_data`; sem rotas HTTP (§3.7 dá `api/progress.py` à T8.2; o read model fica pronto); reagendar os cards existentes ao ativar não implementado; `repo.save_fsrs_parameters` incompatível com o array canónico (proposta para a linha T2.2); sem evento publicado. |
| T8.2 | #15 | 01/12/2026 | `backend/app/ext/cefr/audit.py` (novo): auditoria CEFR mensal A.6 — evidência do mês de até 3 gravações (verbatim filtrado + métricas + CAPT medida + snapshots semanais), painel N examinadores + juiz separado, citação verbatim obrigatória por banda, veredito fundido com plano das 4 semanas gravado em `ep.cefr_snapshots.fusion_audit_md` (marcador `<!-- cefr-audit: YYYY-MM -->`, idempotente, `--force`), recusas tipadas (`disabled`/`no_provider_key`/`month_in_progress`/`no_learner_evidence`/`insufficient_sessions`/`insufficient_evidence`/`no_snapshot_to_attach`), telemetria por chamada, worker `cefr_audit` e CLI `python -m app.ext.cefr.audit {run,show}`. `backend/app/ext/api/progress.py` (novo): `GET /progress` com séries semanais (WPM/MLR/fillers, índice PB→EN, 5 bandas), retenção FSRS real × alvo, tempo por pilar, custo R$/h, Confidence Trend (média móvel de 5 frases da confiança medida, atribuição MIT EchoWise), baseline H1 × H6 por uploads etiquetados, replay das faixas de palavras e "o que mudou" com melhoras e pioras; `GET /progress/cefr.csv`; tela aditiva `/progress/evolution` em SVG puro. **78 testes backend** (47+31) + **38 vitest**; suíte 2213 passed/6 skipped; ruff/mypy/roadmap_sync/validate_schemas verdes. | Sem scheduler: `cefr.audit` não tem produtor — a linha canónica declara `producer: "scheduler (pending)"` e o disparo é por CLI/cron externo, único evento nessa condição; painel default = 1 examinador + juiz porque só `diagnostic_frontier` garante `json_schema` (`panel_profiles` aceita N); baseline H1/H6 sem tabela canónica (etiquetas no `source`/`context` do manifesto da T7.5; sem rota de escrita); fusão só no snapshot semanal mais recente do mês (mês sem snapshot recusa); Confidence Trend depende da confiança medida no `words_json` (sem ela `available:false`); replay das faixas não reaplica o histórico de parâmetros da T8.1; medição live do painel/auditoria não executada (sem chaves/H1) — §R4.9 "não medido"; página aditiva e item de navegação são costura do orquestrador; sem dependências novas. |
| T9.1 | #22 | 02/12/2026 | `eval/e2e/` (novo, 7 ficheiros): **suíte E2E do ciclo fechado** `python eval/e2e/run_closed_loop.py` — 9 passos (§4) executados pelos módulos reais com provedores offline (verbatim → CAPT → audit_tracker → insights v2 → cards/postprocess → revisão A.4+T6.2 → reinjeção → detector → FSRS) e **6 passos do minigame** (`word_game_loop`: banco → enriquecimento → distratores validados → áudio HVPT → jogo → ranking); **âncoras**: o mesmo `utterance_id` atravessa evidência→insight→review→FSRS (`cited_in_insight=true`, `review_log_utterance_id` igual) e o uso espontâneo move o card usado enquanto o não usado mantém o `due_at`; `python eval/e2e/traps_check.py` verifica as 6 armadilhas do K2 §5 (5 PASS + 1 PENDENTE humano; 1 434 ficheiros de runtime) e alimenta a §R4.6; `--live` exige chaves + gravações H1 e **recusa limpa** sem elas; `backend/tests_ext/test_e2e_closed_loop.py` (5 testes) mantém a suíte no gate; issues abertas **#16** (JWT seam), **#17** (ponte SSE), **#18** (scheduler de ticks), **#19** (reagendar FSRS) e **#20** (latência/custo live + H1). Landou junto com a T9.2 no PR #22. | Sem chaves de provedor e sem gravações H1: p50/p95 por modo, custo/h real e as medições live de verbatim/CAPT/prosódia continuam **"a medir"** (§R4.1/§R4.3/§R4.4), com os comandos exatos e a issue #20. H3/H4 em **"PENDENTE (humano)"**: a estrutura está ativa, a rotina semanal não começou (§R7 vazia, §8 H3/H4 desmarcados). O E2E não exercita a SSE entre processos (issue #17) nem os ticks agendados (issue #18). Medição de suporte do E2E (não é a meta §9): p50 28,0 ms / p95 169,5 ms com provedores falsos. |
| T9.2 | #22 | 02/12/2026 | `infra/backup/` (novo, 3 scripts Python stdlib + 7 artefatos: plano JSON, env example, crontab e 4 unidades systemd): `backup.py` (dump PostgreSQL `--format=custom` por `docker exec` ou cliente direto, store de áudio por `mc mirror` ou `tar`, manifesto sha256 por objeto, `report.json`, retenção de 14 cópias diárias + 1/semana ISO, verificação PGDMP + `pg_restore --list` no próprio run, `--dry-run`/`--selftest`), `restore.py` (`verify`, `drill` na base descartável `ep_restore_drill` com contagens de verificação, `restore` de produção só com `--allow-production`/`--include-audio`), `verify_restore.py` (o teste **sem Docker**: roundtrip SQLite na forma de `ep.utterances`, manifesto→tar→extract→sha256 com deteção de byte alterado, PGDMP + "skipped" honesto, aritmética de retenção). **Privacidade** `backend/app/ext/privacy/` (retention/worker/CLI/errors) + `api/privacy.py`: retenção configurável (env > `flags.yaml` > 90) com kill switch, varredura idempotente, preservação de `cards/`/`words/`/`scripts/`/`episodes/`/`dossiers/`/`human/` e dos sidecars JSON dos takes, `GET`/`DELETE /api/ext/privacy/audio` (idempotente, 503 em falha do store), takes de drill com o dono na chave e `list_objects`/`delete` aditivos no cache TTS. **Segredos** `.gitleaks.toml` (extend + allowlist só de placeholders) e job `secrets` reforçado: gitleaks-action + binário 8.24.3 fixado por versão+SHA-256 na história inteira (`fetch-depth: 0`). **Deploy diário** `docker-compose.override.yml` reescrito (imagens do fork, `config/`+`content/` ro, MinIO/`EP_SERVICE_TOKEN` obrigatórios, 15 grupos de workers, perfis `ext|voice|capt`, Caddy HTTPS), `infra/docker/backend.Dockerfile`, `infra/caddy/Caddyfile` (novo), `services/capt-local/Dockerfile`, `.dockerignore` e `.env.example`. **107 testes novos** (41 privacy + 36 backup + 10 secrets + 20 deploy). O release `v0.1.0` saiu depois (release PR #10). | Sem Docker nesta máquina (Windows): **não** houve `docker compose up`, `pg_dump`/`pg_restore` reais, `mc` nem boot de contentores — a validação é estática (YAML/JSON) + o drill offline de `verify_restore.py`; o drill humano está na §R6. O job `secrets` (scan do evento + história inteira) passou no CI da PR #22. **Exceção à matriz §6.3:** código backend novo (pacote privacy, router, 1 grupo de workers, 1 campo em settings) e métodos aditivos em `tts/cache.py` + sufixo de dono nos takes de drill (T6.4), tudo documentado. Sem botão de UI: o endpoint tipado é entregue; a tela é do frontend. Sem scheduler: CLI + worker group + cron/systemd; `cefr.audit` continua `scheduler (pending)` e os ticks continuam na issue #18. Takes de drill antigos sem `-u<id>` não são atribuíveis (a retenção por idade cobre); take sem `last_modified` nunca é apagado ("desconhecido ≠ expirado"); `mc mirror` não executado. Anki fora do backup (sem Anki real). `backend/Dockerfile` e workflows `docker-publish*` do upstream intocados — o workflow `Build and publish Docker images` falha em `main` ao publicar em `ghcr.io/artcc/*`, o que não bloqueia o release nem o deploy do fork (ADR-053, §R6). |
| BYOK-core | #26 | 02/12/2026 | Cofre de chaves de instância: `ep.provider_credentials` como **17.ª tabela** (migração `0065_ep_provider_credentials`, encadeada após `0064_ep_schema`; `pg_dump` da CI compara com o bloco canónico); `app/ext/providers/{crypto,store,keys,validation,service,constants}.py` com AES-256-GCM (`v1.<base64url(nonce12‖ct‖tag16)>`, AAD = provider), chave-mestra `EP_BYOK_SECRET` ou HKDF-SHA256(SECRET_KEY), validação online (OpenAI `GET /v1/models`, OpenRouter `GET /api/v1/key`) e chave efetiva **BD > ambiente** (cache 30 s) consumida por `llm_router`, TTS e verbatim; rotas `GET/POST/PUT/DELETE /api/ext/providers` com rate limit 5/15 min e `GET /internal/providers/keys` (service token); **JWT seam fechado** (401/503; issue #16) e `SyntaxError` herdado do upstream em `app/core/deps.py` corrigido; `cryptography>=46` em `requirements-ext.txt`. **79 testes novos** (29 API + 15 crypto + 20 store + 15 validation); testes do backend atualizados (16→17 tabelas). | Sem chave real: a validação online só correu contra `respx`/transporte falso; os testes `needs_postgres` (cadeia 0064→0065, contagem 17, downgrade) ficam ao job `postgres` da CI — esta máquina não tem Postgres/Docker. O caminho válido do JWT foi coberto pelos seams `_decode_token`/`_load_active_user`, não num backend completo a correr. Rate limit em memória (1 réplica) — reiniciar o backend limpa a janela. Cache de chaves com TTL 30 s: a UI pode demorar até 30 s a refletir uma revogação feita fora dela. |
| premium-catalogue | #26 | 02/12/2026 | Catálogo só OpenAI+OpenRouter (§3.6): `voice_fast`→claude-haiku-5.5, `voice_nuance`→claude-sonnet-5.5, `voice_openai` (gpt-6.2-sol), `diagnostic_frontier` inalterado, `stt_verbatim`→gpt-transcribe + timing `whisper-1` até 26/02/2027, `tts_reference`/`tts_hvpt`→gpt-4o-mini-tts em `/audio/speech` (2 e 4 vozes, acentos por `instructions`), `embeddings`→text-embedding-3-large@1536, CAPT `provider: none` e `forbidden_models` revisto; adaptadores OpenAI de TTS/verbatim, `llm_router` a ler a chave efetiva e `dimensions` nas embeddings; `test_premium_config.py` (20 testes) fixa o contrato. A suíte da branch fechou **2540 passed / 6 skipped**. | Sem chamadas reais: verbatim/F1, acentos HVPT e naturalidade das vozes **não medidos**; o preço por caractere do TTS (`[15, 25]`/1M) e o preço/min do `gpt-live-transcribe` são **estimativas** (só o preço/min oficial do TTS está no perfil), a medir em §R4; `pcm16` no `/audio/speech` não implementado (o caminho é MP3); a identidade da cache TTS ganhou `provider`, pelo que o 1.º deploy regenera clipes (custo único); `eval_verbatim --live` continua no cliente AssemblyAI (ferramenta de fork, fora dos gates). Calendário de deprecação do TTS/`whisper-1` na §R6. |
| voice-live | #26 | 02/12/2026 | `services/voice-engine/voice_engine/pipelines/live.py` (novo): ponte LiveKit room ⇄ `wss://api.openai.com/v1/live/sessions` (`session.start` com modelo/instruções A.1b+cauda A.2/voz/PCM16 16 kHz, append do áudio do aluno, deltas de áudio/transcrição, fork T4.2 uma vez por turno, barge-in sem frame de cancel, spans de latência, fim → `session.ended`); `EP_VOICE_ENGINE=auto|live|realtime|cascade` e `select_engine` com preferência live; fallback **Realtime** (`alt: [{model: gpt-realtime-2.1, api: realtime}]`) em falha de handshake, sem `session.ended` duplicado; chaves efetivas via `GET /internal/providers/keys` (cache 30 s, nunca logadas). **38 testes novos** em `tests/test_live.py`; `pytest services/voice-engine` **227 passed** (re-verificado nesta consolidação). | Sem chave real: handshake, nomes exatos de campos/eventos, latência de São Paulo e p50/p95 **não medidos** (spans saem com `measured_from=""`); turnos delimitados localmente (o contrato não tem eventos de VAD do servidor); a cascata antiga continua no código para forks e exige os adaptadores Deepgram/Cartesia; `ep.voice_sessions.engine` mantém `realtime`; custo do Modo B fora do ledger (herdado da T4.1). |
| byok-ui | #26 | 02/12/2026 | Frontend de primeiro arranque: `frontend/src/features/providers/` (`ByokGate` + `ProvidersForm` + `api`/`useProviders`/`types`), integração no layout `(app)` e página **Configurações › Chaves de IA**; catálogos i18n `frontend/messages/*.json` (15 locales) recuperados do build publicado do upstream e commitados com teste-guarda; máscara `last4`/fonte/data, validação antes do `PUT`, revogação 204 com confirmação e nada da chave em `localStorage`/DOM/URL. **27 testes vitest novos**, `tsc`/eslint verdes na branch; suíte completa da branch 3234 passed + 1 falha conhecida do upstream (`tests/seo.test.ts`, separador `/` vs `\` no Windows). | Sem verificação humana no browser e sem `next build`/Playwright (não pedidos); os testes frontend **não foram re-executados** nesta consolidação (sem `node_modules` no worktree de docs, que só corre os gates Python). O ecrã `/settings/providers` faz bypass do gate de propósito, para desbloquear/consertar uma chave em falta. |
| Test fix (#30) | #30 | 05/12/2026 | `backend/tests_ext/test_episode.py`: os testes de payload/download fixavam `NOW=2026-12-02` mas chamavam `build_payload`/rotas sem `now`/`day`, apanhando o relógio real — a suíte de `main` ficou vermelha a partir de 03/12 (`3 failed, 2538 passed`). Passam `now=NOW` e `{"day": "2026-12-02"}`; 80 testes do ficheiro, ruff e CI verdes. | Defeito pré-existente (só testes) apanhado na validação desta consolidação; nenhum código de produção alterado. |
| SSE bridge (#17) | #32 | 05/12/2026 | `app/ext/events/bridge.py`: consumidor do grupo `sse_bridge` (uma task por evento) que lê `utterance.verbatim_ready`/`capt_ready`/`insights.ready` e os entrega ao fan-out local por `EventBus.dispatch` (dedupe por `(evento, id)`, sem republicar); `install_stream_bridge` embrulha `app.router.lifespan_context` no seam `mount_ext` e só instala com `EP_EVENT_TRANSPORT=redis_streams`; **17 testes** em `test_stream_bridge.py` (bridge→SSE real, memória não instala, poison/read failure não matam, stop limpo, sem entrega dupla); suíte 2557 passed/6 skipped. | Sem Redis real nesta máquina; assume **uma réplica** de backend (consumer group distribui); o grupo criado em id `0` reproduz a história retida uma vez no primeiro arranque. |
| Tick scheduler (#18) | #31 | 05/12/2026 | `app/ext/scheduler/` (schedule/service/CLI): `daily.tick` 05:00, `weekly.tick` seg 04:00 e `cefr.audit` 1.º dia 04:00 em America/Sao_Paulo; `weekly`/`cefr.audit` reportam o período **fechado** (`lookback_periods`/`completed_period_start`) porque `cefr_snapshot` janela a semana e `cefr_audit` recusa `month_in_progress`; marcadores `ep:scheduler:<event>:<chave>` (TTL 2/9/40 d) antes do publish; `run`/`--once`/`status`; serviço `scheduler` no compose + `EP_SCHEDULER_ENABLED`/`EP_SCHEDULER_POLL_S`; **68 testes** (scheduler + deploy); suíte 2588 passed/6 skipped. | Docker indisponível: compose validado estaticamente, não arrancado; transporte em memória recusado no CLI; marcador antes do publish deixa a janela "processo morre entre claim e publish" (nunca duplica); `planner` continua *lazy* (sem grupo de worker). |
| FSRS reschedule (#19) | #33 | 05/12/2026 | `app/ext/srs/reschedule.py` (`reschedule_preset`/`RescheduleReport`): replay dos cards/words com estado contra os logs append-only (`ReviewLog` por `card_id_for`) e `Scheduler.reschedule_card` sob os pesos ativos; promoção/`activate`/rollback chamam o seam dentro de SAVEPOINT (falha do replay não desfaz a ativação); sem logs é `skipped`, estado/log ilegível é `failed`; CLI `reschedule --dry-run`; `repo.save_fsrs_parameters` grava o array canónico de 21 pesos; **+15 testes** e `test_db.py` atualizado; suíte 2552 passed/6 skipped. | Sem o extra `fsrs[optimizer]` e sem 640 revisões reais: nenhuma promoção/rollback real exercitada; o reagendamento é síncrono na transação de ativação (grid grande alonga a transação); modelos/migrações/contratos intocados. |
| Capi avatar (#35) | #35 | 06/12/2026 | `frontend/src/features/capi-avatar/`: motor `capi-animation-engine@1.1.0` (subpaths, sem Remotion), classificador DSP→12 visemes (`lipsync.ts`), hook Web Audio 30 fps para `<audio>`/`MediaStream` sem echo (`useCapiLipSync.ts`), planos de gestos com semente compilados no timeline do motor e rodados a cada 20 s (`gesture-plan.ts`), `CapiAvatar`/`CapiVoiceProvider` e rota de pré-visualização `/capi-preview` (amostra TTS, microfone e ficheiro). **12 testes vitest** novos; `tsc`/lint/build verdes. | Sem verificação em iOS/Safari e sem E2E Playwright; o microfone exige gesto do utilizador (autoplay) e não é gravado; o avatar 3D antigo (`components/avatar3d`, `public/models/capi.glb`) ainda não foi substituído pelo novo avatar SVG na conversa — fica para a integração seguinte. |
| Identidade Capi Languages (#37) | #37 | 06/12/2026 | Repositório renomeado para `frederico-kluser/capi-languages` (remote `upstream` removido); rebrand completo de README/AGENTS/CLAUDE/DEVELOPMENT, metadata/SEO, e-mails, i18n (15 locales), Docker/compose (`capi-*`, `capi_languages`, `/opt/docker/capi`), MinIO/Caddy/backup/systemd; persona `Lingu`→`Capi` em prompts/copy/testes; avatar 3D renomeado para nomes neutros; logos/favicons/OG novos gerados do Capi; `COMMERCIAL_LICENSE`/CLA e workflows herdados apagados; ADR-067. **3246 testes frontend** (1 falha Windows-only `tests/seo.test.ts`, separador `/` vs `\`), `tsc`/lint/build verdes, backend 155 testes de persona verdes, `roadmap_sync --check`/`validate_schemas`/`lint_content` OK, `v0.4.0` publicada. | GitGuardian sinaliza a password dummy do workflow upstream apagado (falso positivo documentado em `.gitguardian.yaml`; gitleaks passa); copy Cloud/hosted da landing e das páginas legais continua por limpar; URLs canónicas usam o placeholder `capi-languages.app` até o domínio real ser configurado (`NEXT_PUBLIC_SITE_URL`). |
| Avatar na conversa (#38) | #38 | 06/12/2026 | `createAudioQueue(ctx, onIdle, tap)` liga cada fonte TTS a um `MediaStreamAudioDestinationNode`; `ConversationMode` alimenta o `CapiAvatar` com esse stream (o tutor fala como Capi), com lipsync a 30 fps, planos de gestos e `animated`/`prefers-reduced-motion`; `MediaStream`/`HTMLMediaElement` guardados para jsdom; **2 testes novos** do tap (ligação e tap fechado não quebra playback) e **155 testes** de `ConversationMode` verdes; `tsc`/lint/build verdes. | A verificação numa sessão de voz real fica para o deploy (sem Docker/backend nesta máquina); chat escrito, bolhas da landing e tour ainda usam o avatar 3D; limpeza da copy Cloud pendente. |
| Apresentação self-hosted (#40) | #40 | 06/12/2026 | Landing/FAQ/legal/`docs/index.html` passam a apresentar o Capi Languages como software AGPL-3.0 **self-hosted**: removida a secção e as chaves `modes.*` (Cloud vs self-hosted), reescritas as respostas de custo/dados, termos e privacidade (o projeto não vende assinaturas nem processa pagamentos; o operador de cada instalação define acessos, providers e dados); `billing.pricingContext` idem; traduções dos 14 locales geradas por LLM (gemini-2.5-flash-lite via OpenRouter) com placeholders preservados; specs `public-site`/`seo`/`subscriptions-freemium` atualizadas; testes landing/LandingFAQ ajustados. **3248 testes frontend** (1 falha Windows-only `tests/seo.test.ts`), 53 testes focados, `tsc`/lint/build verdes; 30 catálogos JSON válidos e sem `Capi Cloud`/`hosted service`. | Traduções são automáticas — revisão nativa das páginas legais recomendada antes de lançamento público; a UI de billing para operadores que ativem Stripe permanece no código (só as alegações do projeto foram removidas). |
| Motor 1.3.0 + chaves locais (#45) | #45 | 06/12/2026 | `capi-animation-engine` 1.1.0→1.3.0 (traz `VoiceLipsync`/`mouthFromVoiceMouth`/`<AnchorMic>`); núcleo de lipsync validado em modo mudo contra a amostra TTS: lag −30 ms, silêncio e ruído mantêm `open=0`, 7,8 mudanças de boca/s, correlação 0,66 com o RMS; vídeo de 10,00 s gerado pelo estúdio e revisto por IA multimodal (lipsync 7/10, voz 7/10, veredicto `sync`, transcrição Whisper compatível); Compose dev/prod passa a encaminhar `OPENROUTER_API_KEY` e `EP_BYOK_SECRET`; `.env` local (gitignored) com as chaves OpenAI/OpenRouter validadas, `providers_status.ready=true` (fonte env) e gate BYOK libertado sem ecrã de configuração; app com `tsc`/lint/build verdes. | Sem Docker/Postgres/Redis nesta máquina, a stack completa e a variante DB do cofre não foram executadas — a validação foi frontend/env, sem som; o servidor local ficou apenas com o preview e o QR para telemóvel. |
| Capi da engine em todo o app (#47) | #47 | 07/12/2026 | Substituição das superfícies 3D pelo **Capi da engine** (`CapiEngineAvatar` → `<Anchor>` SVG, capivara, `mundodev`) no chat escrito, bolhas da landing e tour; a boca da conversa passa a usar o núcleo de lipsync da engine (`VoiceLipsync`/`VoiceMouth` → `<Anchor mouth>`) em vez do classificador próprio; interface segue o idioma nativo do utilizador (`ui_locale` → `native_language`, `NEXT_LOCALE`, uma recarga e persistência) com testes de `preferredUiLocale`; botão de voz em destaque no dashboard; mensagem própria para microfone em origem insegura e WebSocket configurado para `:8000`. Suíte frontend **3252/3253** (falha Windows-only `tests/seo.test.ts`), `tsc`/lint/build verdes; validado no browser: login EN→PT, sessão de voz liga e a Capi fala, VAD ativo, `A OUVIR...`, preview com `BOCA: 0.96` do núcleo da engine. | Teste com microfone físico não foi automatizado (usei dispositivo falso); no telemóvel por HTTP a boca não é capturada porque `getUserMedia` exige HTTPS/localhost (a UI agora explica); o formato de áudio por voz continua a depender do backend de TTS/STT. |
<!-- END:R5 -->

## R6. Operação

<!-- BEGIN:R6 -->
**Comandos de desenvolvimento** *(T0.2)*

Setup canônico (com Docker): `cp .env.example .env`, preencher `SECRET_KEY`/`POSTGRES_PASSWORD`/`REDIS_PASSWORD`, depois `docker compose up -d --build` (frontend :3000, backend :8000, Postgres 16 + pgvector, Redis 7, MinIO e workers pelo perfil `ext`).

Nesta máquina (Windows sem Docker/Postgres/Redis), o caminho suportado é o **modo offline** da extensão:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-ext.txt -r backend\requirements-ext-dev.txt
.\.venv\Scripts\python.exe scripts\roadmap_sync.py --check      # fonte única
.\.venv\Scripts\python.exe scripts\validate_schemas.py          # contratos JSON
.\.venv\Scripts\python.exe scripts\lint_content.py              # conteúdo pedagógico
.\.venv\Scripts\python.exe -m pytest backend\tests_ext -o addopts="" -q
.\.venv\Scripts\python.exe -m ruff check backend\app\ext backend\tests_ext packages\llm_router scripts
.\.venv\Scripts\python.exe -m pytest services\voice-engine -q          # protocolo 4/3/2, engine A/B (T5.3)
.\.venv\Scripts\python.exe -m pytest services\capt-local -q            # CAPT local offline (T6.4)
```

Consulta SQL de prova (nível + 1 conversa persistida), quando houver Postgres:

```sql
SELECT u.id, u.email, sp.id AS study_plan_id, sp.target_language
FROM users u JOIN study_plans sp ON sp.user_id = u.id ORDER BY u.id DESC LIMIT 1;
SELECT id, user_id, created_at FROM conversations ORDER BY id DESC LIMIT 1;
```

Healthchecks: `curl -f http://localhost:8000/health` (upstream) e `curl -f http://localhost:8000/api/ext/health` (extensão, devolve o perfil ativo).

**Release e CI (02/12/2026).** O `v0.1.0` está **tagged e released**: a tag `v0.1.0` aponta para
`255441df` e a GitHub release foi publicada no mesmo dia pela release PR **#10**
(`chore(main): release 0.1.0`, release-please; a tag `v*` é imutável por ruleset). No push do 0.1.0,
`Release Please`, `Release from changelog` e `OpenSSF Scorecard` ficaram **verdes**. O CI da PR #10 passou.
**Desde a correção**, o push a `main` passa **por inteiro** (run `46824977242`, commit `8f207a22`, todos os
jobs incluindo `build`): a **PR #23** (`fix/ci-build-conventional-range`) corrigiu o gate de commits
convencionais: o `BASE_SHA` resolve para `github.event.pull_request.base.sha` em PRs e para
`github.event.before` em pushes, então o gate só policia os commits deste repositório — o histórico herdado
do upstream deixou de o fazer falhar. O único workflow vermelho em pushes a `main` é o upstream `Build and
publish Docker images`, que tenta publicar em `ghcr.io/artcc/*` com o token do fork (sem permissão no
pacote do upstream): **decisão registada — não tocar** (mantém o merge do upstream barato); o deploy do
fork é o compose abaixo e não depende dele. No CI, o job
`PostgreSQL (migration, hybrid search, triggers)` corre os testes `-m needs_postgres` contra um pgvector
real (cadeia Alembic completa, `pg_dump` contra o bloco canónico, busca híbrida e triggers append-only) e
**bloqueia o merge**; o `Extension backend` corre também `services/voice-engine` e `services/capt-local`
(*offline*); o `secrets` corre o gitleaks em duas passagens (ADR-052) e é dependência do `build`.

**Deploy de uso diário (VPS com HTTPS, ou máquina local + Tailscale)** *(T9.2)*

Uma vez, na raiz do repositório:

```bash
cp .env.example .env
# editar .env (nunca versionar):
#   POSTGRES_PASSWORD, REDIS_PASSWORD, SECRET_KEY   (openssl rand -hex 32)
#   MINIO_ACCESS_KEY, MINIO_SECRET_KEY              (openssl rand -hex 24)
#   EP_SERVICE_TOKEN                                (openssl rand -hex 32)
#   EP_BYOK_SECRET=<>=32 chars>                     (opcional; vazio = HKDF de SECRET_KEY;
#                                                    NÃO mudar depois de guardar chaves)
#   EP_SITE_ADDRESS=<o domínio ou o nome Tailscale>
#   EP_ACME_EMAIL=<email do Let's Encrypt>          (só domínio público)
#   EP_HTTP_PORT=80  EP_HTTPS_PORT=443              (produção; local: 8080/8443)
#   COOKIE_SECURE=true                              (obrigatório com HTTPS)
docker compose --profile ext up -d --build
docker compose --profile ext ps
curl -fsS "https://$EP_SITE_ADDRESS/api/ext/health"
```

- **Chaves de IA (BYOK):** **não** é preciso pôr `OPENAI_API_KEY`/`OPENROUTER_API_KEY` no `.env`
  (ficam só como fallback de operação). No primeiro login, o ecrã **Configurações › Chaves de IA**
  pede as duas chaves, valida-as online e guarda-as cifradas; o app só liberta depois de `ready`.
- **VPS com domínio:** `EP_SITE_ADDRESS` = domínio com DNS para o VPS e portas 80/443 abertas → o Caddy
  emite o certificado (Let's Encrypt) sozinho.
- **Local + Tailscale:** `EP_SITE_ADDRESS=<nome>.<tailnet>.ts.net`, `EP_HTTP_PORT=8080`,
  `EP_HTTPS_PORT=8443`, `tailscale up` na máquina; o telemóvel entra pela tailnet. Sem domínio público não
  há ACME: aceite o certificado interno do Caddy uma vez no browser ou use `tailscale cert` (o
  `infra/caddy/Caddyfile` documenta as duas linhas).
- **Perfis opcionais:** `--profile voice` sobe o voice-engine local (LiveKit Cloud; em produção ele corre
  em us-east pelo `infra/livekit/`, com o motor `live`/GPT-Live por omissão e `realtime` como fallback);
  `--profile capt` sobe o CAPT local (~3 GB; 1,2 GB de pesos no primeiro uso) — perfil **fork-only**, o
  catálogo canónico mantém o CAPT desligado.
- **Scheduler:** o serviço `scheduler` (mesma imagem do backend, `python -m app.ext.scheduler run`) sobe com
  o perfil `ext` e é o produtor de `daily.tick`, `weekly.tick` e `cefr.audit`. Estado sem publicar:
  `docker compose exec scheduler python -m app.ext.scheduler status`; recuperar ticks vencidos uma vez:
  `docker compose exec scheduler python -m app.ext.scheduler run --once`; logs:
  `docker compose logs -f scheduler`. `EP_SCHEDULER_ENABLED=false` desliga-o sem remover o serviço.
- **Nunca** há segredo no compose: MinIO e `EP_SERVICE_TOKEN` são obrigatórios por `${VAR:?}`; as chaves
  BYOK entram pela UI (cifradas na BD) e o `EP_BYOK_SECRET` vem do `.env`, nunca do repositório.

**Backups (todo dia 04:30 UTC) e restauração** *(T9.2)*

O `backup.py run` grava em `$BACKUP_DIR/YYYY-MM-DD/`: `postgres.dump` (base inteira em
`pg_dump --format=custom`, verificado no fim do run com PGDMP + `pg_restore --list` quando o cliente
existe), `minio/` (modo mirror) ou `audio.tar.gz` (modo tar), `audio-manifest.json` (tamanho + sha256 de
cada objeto) e `report.json`. Retenção: as **14 cópias diárias** mais recentes **mais** uma por semana ISO
(8 semanas); a cópia de hoje nunca é apagada. Instalação, backup e drill:

```bash
# 1. Uma vez: configuração (0600, fora do git) e filesystem
sudo install -d -m 0750 /opt/docker/freelingo/backups /etc/english-project
sudo install -m 0600 /opt/english-project/infra/backup/backup.env.example /etc/english-project/backup.env
sudo nano /etc/english-project/backup.env   # BACKUP_DIR/POSTGRES_*/MINIO_*
sudo chmod 0600 /etc/english-project/backup.env

# 2. Simular sem executar (mostra os comandos exatos)
sudo env EP_BACKUP_CONFIG=/etc/english-project/backup.env python3 /opt/english-project/infra/backup/backup.py dry-run

# 3. Backup real de hoje + verificação + retenção
sudo env EP_BACKUP_CONFIG=/etc/english-project/backup.env python3 /opt/english-project/infra/backup/backup.py run
ls -lh /opt/docker/freelingo/backups/$(date -u +%F)/

# 4. Verificar o backup do dia (PGDMP + pg_restore --list + manifesto sha256)
sudo env EP_BACKUP_CONFIG=/etc/english-project/backup.env python3 /opt/english-project/infra/backup/restore.py verify \
  --backup-dir /opt/docker/freelingo/backups/$(date -u +%F)

# 5. DRILL: restaurar numa base descartável ep_restore_drill (não toca em produção) + contagens
sudo env EP_BACKUP_CONFIG=/etc/english-project/backup.env python3 /opt/english-project/infra/backup/restore.py drill --execute

# 6. Drill do áudio (opcional: espelha o MinIO de volta e verifica os hashes)
sudo env EP_BACKUP_CONFIG=/etc/english-project/backup.env python3 /opt/english-project/infra/backup/restore.py drill --execute --include-audio

# 7. Produção: só numa janela de manutenção, depois de um backup fresco do dia
sudo env EP_BACKUP_CONFIG=/etc/english-project/backup.env python3 /opt/english-project/infra/backup/restore.py restore \
  --execute --allow-production --include-audio

# 8. Agendar (escolher um): systemd ou cron
sudo install -m 0644 /opt/english-project/infra/backup/systemd/ep-*.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ep-backup.timer ep-restore-drill.timer
systemctl list-timers 'ep-*'
#   ou: sudo install -m 0600 /opt/english-project/infra/backup/crontab.example /etc/cron.d/english-project
```

O critério de "restauração testada" é o passo 5 (contagens > 0 de `users`, `ep.utterances`,
`ep.spoken_cards` e `ep.voice_sessions`) e o passo 6 (hash do áudio); ver o ficheiro na pasta não conta
como drill. O `restore` de produção só corre com `--allow-production`, em janela de manutenção.

**Retenção de áudio e "apagar meus áudios"** *(T9.2)*

- **Áudio bruto** (turnos de conversa, uploads humanos, tentativas de pronúncia em `utterances/` e os
  ficheiros áudio de `takes/`) é apagado depois de **90 dias** (ADR-006/ADR-051). Cadeia de configuração:
  `EP_AUDIO_RETENTION_DAYS` (explícito) → `config/flags.yaml:audio_retention_days` → 90; kill switch
  `EP_AUDIO_RETENTION_ENABLED=false`.
- **Preservado sempre:** áudio pago dos cards (`cards/`), banco de palavras (`words/`), falas e MP3 do
  episódio (`scripts/`, `episodes/`), dossiês (`dossiers/`) e manifestos de consentimento (`human/`). A
  transcrição, as métricas e o histórico FSRS ficam mesmo quando o áudio sai — apagar o áudio não reescreve
  a evidência.
- **"Apagar meus áudios":** `DELETE /api/ext/privacy/audio` (autenticado) apaga todas as gravações do
  titular independentemente da idade, limpa `audio_s3_uri` e é idempotente (`already_empty: true` na
  repetição); falha do MinIO → `503` (nunca um "apagado" falso). `GET /api/ext/privacy/audio` mostra a
  política e quantos objetos/bytes estão guardados.
- **Operação manual:** `python -m app.ext.privacy {status,plan,purge,erase-user --user-id N}` (o `plan`
  não apaga nada). A varredura diária corre pelo grupo `audio_retention`, que reage ao `daily.tick` do
  serviço `scheduler`; no deploy, o cron/systemd de `infra/backup` corre o CLI independentemente.

**Segredos: onde vivem e rotação** *(T9.2)*

- Segredos vivem **só** no `.env` da VPS (`chmod 600`), no `EnvironmentFile` do systemd, no
  `infra/backup/backup.env` e nos GitHub Secrets do CI; as chaves BYOK guardam-se **cifradas** em
  `ep.provider_credentials` e a chave-mestra fora da base de dados (ver a subsecção BYOK abaixo). O
  gitleaks corre no intervalo do PR **e** na história inteira (`--log-opts=--all`, ADR-052); um segredo
  no histórico resolve-se por **revogação + rotação**, nunca por reescrita.
- **Chave de IA (OpenAI/OpenRouter):** o caminho canónico é a UI (ver **BYOK: chaves, rotação e
  chave-mestra** abaixo). `OPENAI_API_KEY`/`OPENROUTER_API_KEY` no `.env` são só fallback de operação:
  nesse caso, gerar a nova no painel do provedor → colar no `.env` → `docker compose restart backend
  workers` (e `voice-engine` se aplicável) → sessão de fumo (1 conversa de 1 min + um card com áudio) →
  só então revogar a chave antiga.
- `SECRET_KEY` (JWT): `openssl rand -hex 32` → `.env` → `docker compose restart backend` (todos fazem login
  de novo). `POSTGRES_PASSWORD`: `ALTER USER ...` → `.env` → `docker compose up -d`. MinIO: par novo →
  atualizar o utilizador `ep` (ou recriar o serviço no mesmo volume) → `.env` → restart.
  `EP_SERVICE_TOKEN`: `openssl rand -hex 32` → `.env` → restart backend + voice-engine.
- Se uma chave **vazar**: revogar primeiro no provedor, rodar como acima e correr
  `gitleaks git --log-opts=--all`; abrir issue com o ID da tarefa.

**BYOK: chaves, rotação e chave-mestra** *(PR #26)*

- **Onde vivem:** a UI **Configurações › Chaves de IA** (`/settings/providers`) é o caminho canónico.
  As duas chaves são validadas online e guardadas cifradas em `ep.provider_credentials`
  (AES-256-GCM, envelope `v1.<base64url(nonce12‖ct‖tag16)>`, AAD = provider); a chave-mestra vive
  **fora** da base de dados (`EP_BYOK_SECRET`, ou HKDF-SHA256 de `SECRET_KEY` quando está vazio). O
  browser só vê `last4`, `source` (`db`/`env`) e `validated_at`; a chave nunca volta numa resposta,
  num log ou num evento. `OPENAI_API_KEY`/`OPENROUTER_API_KEY` no `.env` são apenas fallback e a
  precedência é **BD > ambiente**.
- **Rotação e revogação (sem reinício):** colar a chave nova e **Validar e guardar** → valida online,
  regrava o ciphertext e invalida a cache (a leitura seguinte já serve a chave nova); **Revogar** faz `DELETE`
  (204 idempotente) e o fallback de ambiente volta a valer. Se revogar sem fallback, o ecrã de
  primeiro arranque bloqueia o app de novo. A validação/save tem rate limit de **5 tentativas/15 min
  por utilizador** e o erro é genérico PT (`invalid`, `forbidden`, `quota`, `rate_limited`,
  `unreachable`, `timeout`, `management_key`, `unknown`), sem corpo cru do provedor.
- **Chave-mestra (`EP_BYOK_SECRET`):** ≥32 caracteres, base64url ou UTF-8. Mudá-la (ou mudar o
  `SECRET_KEY` quando ela está vazia) torna as chaves guardadas **ilegíveis**: o `GET /providers`
  devolve `configured=false` + `error` e o ecrã BYOK pede as chaves outra vez — **não** existe
  re-cifra automática (`key_version` está reservado para esse caminho). Recomendação: definir
  `EP_BYOK_SECRET` explícito e estável, de forma a que rodar o `SECRET_KEY` (JWT) não invalide o
  cofre.
- **Backup:** o `postgres.dump` inclui `ep.provider_credentials` (ciphertext + metadados), mas um
  backup **não** restaura chaves utilizáveis sem a chave-mestra. Guarde o `EP_BYOK_SECRET` (ou o
  `SECRET_KEY`) no gestor de segredos da operação, **separado** do backup da base de dados; ao
  restaurar noutra instância, use o mesmo valor ou reconfigure as duas chaves na UI. A chave-mestra
  nunca vai para o Git, para o dump de áudio nem para os relatórios do backup.
- **Réplica única:** o rate limit da validação é em memória; com duas réplicas passam a existir duas
  janelas de 5/15 min (e reinícios limpam a janela). Antes de escalar o backend, mover o contador para
  Redis (não implementado).
- **Calendário de deprecação (dívida datada):** **06/01/2027** — shutdown do `gpt-4o-mini-tts` em
  `/v1/audio/speech`; até lá implementar o caminho Realtime texto→áudio (`gpt-realtime-2.1-mini`,
  PCM16 24 kHz, vozes `marin`/`cedar`) atrás de `tts_reference.api`; sem ele, cards/HVPT/episódio
  novos ficam sem áudio (o áudio em cache continua a tocar) e o `alt` responde
  `TTSEngineUnavailable` com a nota de migração. **26/02/2027** — shutdown do `whisper-1`: a segunda
  passagem de timing desliga por `timing_until` e `words=None` passa a ser o estado normal; WPM por
  duração e pausas por VAD continuam medidos, MLR/pausas internas passam a **não medidos**. **20/01/2027** —
  o `gpt-realtime` original já está substituído pelo `gpt-realtime-2.1` (fallback do GPT-Live). Depois
  das datas, re-adicionar `gpt-4o-mini-tts`/`whisper-1` a `forbidden_models` e atualizar §3.6, §R3 e
  §R4.

**Contribuições para o projeto original (opcional)** *(ADR-067)*

O repositório é independente: **não existe remote `upstream`** nem merge mensal. Para propor uma
correção ao FreeLingo original, cria-se uma branch a partir do estado atual, extrai-se o patch
(`git diff`/`git format-patch`) e envia-se voluntariamente para `artcc/freelingo` pela interface do
GitHub — o que é aceite lá não volta automaticamente para aqui. Regras que continuam válidas:
nunca rebase/force-push; as costuras (`api/__init__.py`, `workers/__main__.py`, `.env.example`,
`THIRD_PARTY_NOTICES.txt`) são append-only; a atribuição AGPL não pode ser removida.

Bateria completa antes de qualquer deploy:

```bash
cd backend && ../.venv/Scripts/python.exe -m pytest tests_ext -o addopts="" -q --strict-markers
cd .. && python scripts/roadmap_sync.py --check
python scripts/validate_schemas.py
python -m ruff check --config packages/ruff-ext.toml backend/app/ext backend/tests_ext packages/llm_router scripts
python -m mypy backend/app/ext packages/llm_router --ignore-missing-imports
docker compose --profile ext up -d --build
curl -fsS "https://$EP_SITE_ADDRESS/api/ext/health"
```

**A rotina de 60 min, tela a tela (§4.4)** *(T9.2)*

Antes de abrir o browser (2 min): `docker compose --profile ext ps` sem `unhealthy`;
`curl -fsS https://$EP_SITE_ADDRESS/api/ext/health`; se for dia de backup, confirmar o `report.json` mais
recente. Abrir a app no telemóvel (HTTPS ou tailnet) e autorizar o microfone.

| Min | Tela | O que fazer |
| :-- | :-- | :-- |
| 0–15 | **Hoje** (`/today`) | Ler o plano dos Quatro Pilares e o "porquê" de cada atividade; começar pela **Revisão** (`/review`) da fila vencida (pista em PT → falar → ver a nota e o alvo). |
| 15–30 | **Palavras** (`/words` → `/words/game`) | Minigame de escuta: 5 min (≥4 vozes, ritmo livre ou 60/120 s). Depois **Estúdio**/shadowing 10 min: abrir pelo relatório de uma revisão *Again/Hard* ou pelo trecho do dia; 5–8 repetições, 0,75x → 1,0x, parar se a fadiga aparecer. |
| 30–45 | **Fluência 4/3/2** (`/fluency-432`) | Três gravações do mesmo tema (4, 3 e 2 min), mais rápida a cada rodada; não corrigir no meio. |
| 45–60 | **Sessão** (`/sessions`) + **Relatório** | Role-play adversarial de 3 dias/semana (`/sessions/[id]`, persona/cenário/engine; Modo A ou B). No fim, abrir o **Relatório** (`/sessions/[id]/report`): aceitar/editar/descartar cards antes de eles entrarem no FSRS; ler as citações e as métricas de fluência. |
| Fricção | **Dossiê** (`/human`) | 2×/semana + fim de semana: gerar o dossiê do período para o tutor humano, conversar (italki/Toastmasters/Episoden) e subir a gravação com consentimento; marcar o dia de "conversa humana". |
| Semanal | **Evolução** (`/progress/evolution`) | Domingo, 20 min: WPM/MLR/fillers, índice PB→EN, retenção FSRS real × alvo, R$/h, o que piorou (com o mesmo peso do que melhorou). Anotar uma mudança para a semana seguinte. |

Se um dia falhar, não inventar: marcar o mínimo (uma revisão + 2 min de fala já conta) e continuar no dia
seguinte; o FSRS não pune o streak.

**Quando algo falhar** *(T9.2)*

- **Voz não conecta (LiveKit/sessão fica "a ligar"):** confirmar `GET /internal/health` com
  `X-Service-Token` e `docker compose logs -f voice-engine`; sem worker a sessão não abre. Enquanto não
  voltar: **Revisão** (áudio gravado, não precisa de sala), textos upstream e 4/3/2 gravado no telemóvel.
  Não insistir numa sessão nova (cada tentativa reserva token).
- **Pronúncia (CAPT):** já está **desligada por configuração** (ADR-062): a rubrica cai sempre em
  `fallback_without_capt` e a UI diz "não medida" — não é avaria. Para um fork que reative o CAPT
  Azure/Speechace, a falha do provedor também cai em `fallback_without_capt` (ADR-019) e a pronúncia
  nunca é apresentada como medida; nesse dia não treinar pronúncia como se o feedback fosse medido.
- **Provedor de LLM em baixo (OpenRouter/OpenAI):** as sessões e o minigame param, mas o estudo continua
  (revisão com áudio cacheado, shadowing, leitura/escuta upstream). Recusar inventar cards sem evidência;
  reprocessar a sessão quando voltar.
- **TTS em baixo (OpenAI `/v1/audio/speech`):** os cards que já têm áudio continuam; cards novos nascem
  sem áudio e o Estúdio avisa. Evitar o minigame com palavras novas (precisa de ≥4 vozes). Um `429`/5xx
  do TTS não bloqueia a sessão de voz (o motor full-duplex traz o próprio áudio); a partir de
  **06/01/2027** o endpoint desliga de vez (calendário acima).
- **Chave BYOK inválida, revogada ou com saldo esgotado:** o primeiro sintoma é `GET /providers` com
  `error`/`configured=false` ou validações `401/402/403/429`; abrir **Configurações › Chaves de IA** e
  guardar uma chave nova (a validação diz o código). Enquanto faltar uma chave, o app não liberta; se
  falhar só a OpenRouter, o texto para mas o áudio GPT-Live pode continuar (e vice-versa).
- **MinIO em baixo:** `docker compose ps minio`; `docker compose logs -f minio`; `df -h`;
  `docker compose restart minio backend workers`. Sem store não há gravação de áudio: não iniciar sessões
  até voltar. A evidência em Postgres não se perde.
- **Redis em baixo:** workers e SSE morrem (o diálogo não); `docker compose restart redis backend workers`;
  eventos perdidos nesse intervalo não são reprocessados (a DLQ não cobre queda do Redis).
- **Postgres em baixo:** tudo para. Não "consertar" com `alembic` manual; levantar o serviço e, se o volume
  corrompeu, restaurar pelo drill (acima) e registar a incidência na nota da semana.
- **Orçamento:** aos 80% do teto (`EP_MONTHLY_CAP_USD`) o app avisa; aos 100% os opcionais ficam bloqueados
  e o `lite` continua. Custo real em `GET /api/ext/usage` (e `python scripts/usage_report.py`); para a
  semana de testes: `EP_ACTIVE_PROFILE=lite` no `.env` + restart.
- **Falta de tempo no dia:** o mínimo útil é **uma revisão falada + 2 min de fala livre**; o resto encaixa
  no dia seguinte (o FSRS não perde a fila).

**Anki e asbplayer (T7.3, verificação manual pendente do 👤).**

1. Instale o Anki Desktop e o add-on AnkiConnect (*Tools → Add-ons → Browse & Install*, código
   **2055492159**) e reinicie o Anki; `http://127.0.0.1:8765` deve responder `AnkiConnect v.6`.
2. `EP_ANKI_ENABLED=true` e `EP_ANKI_BASE_URL=http://127.0.0.1:8765` (backend em Docker:
   `http://host.docker.internal:8765`; headless: `http://127.0.0.1:8766/api` + `EP_ANKI_API_KEY`). Deck,
   note type e decks de mineração/vocabulário vêm de `flags.yaml['anki']` (ou das `EP_ANKI_*`).
3. `POST /api/ext/anki/export` cria o deck `English::Spoken` com o note type **EP Spoken Card**; repetir a
   chamada devolve `created: false` (idempotente).
4. Reveja no celular (AnkiDroid/AnkiMobile sincronizado via AnkiWeb) e corra
   `POST /api/ext/anki/import/reviews`: `logs_imported` conta só as revisões ainda não importadas e rodar de
   novo não duplica (`skipped_old`).
5. asbplayer: com AnkiConnect configurado na extensão, **Ctrl+Shift+X** manda a frase para
   `English::Mining` (palavras do Yomitan → `English::Vocabulary`); depois
   `POST /api/ext/anki/import/mining` cria cards `proposed` e palavras `source=mining`. Sem Anki, o mesmo
   endpoint aceita `{"payload": "<JSON ou TSV>", "format": "auto"}` (formato em `.work/roadmap/T7.3.md`).
6. `GET /api/ext/anki/status` mostra `enabled`, `reachable`, `api_version`, `deck_ready`, `model_ready`,
   `pending_export` e `exported`.

**Onda 7–8: jobs, painel e CEFR (01/12/2026; atualizado pela T9.2 em 02/12/2026 e pelo fecho das issues
#17–#19 em 05/12/2026).**

- **Scheduler dos ticks:** o serviço `scheduler` (`python -m app.ext.scheduler run`, perfil `ext`) publica
  `daily.tick`/`weekly.tick`/`cefr.audit` em America/Sao_Paulo e mantém marcadores idempotentes por período
  (`ep:scheduler:<event>:<chave>`, TTL 2/9/40 dias). `--once` publica só o que está vencido (nunca um tick
  futuro) e `status` mostra o estado e os próximos instantes sem publicar. `weekly.tick` e `cefr.audit`
  reportam o período **fechado** (segunda-feira e mês anteriores); um tick atrasado recupera o período uma
  vez e o marcador impede repetições. Os grupos de workers reagem aos ticks; os jobs continuam a aceitar
  disparo manual pelas CLI/callables:

  ```powershell
  cd backend
  .\.venv\Scripts\python.exe -m app.ext.cefr snapshot --week-start 2026-12-01 --user-id 1  # snapshot semanal (T7.2)
  .\.venv\Scripts\python.exe -m app.ext.cefr export --user-id 1 --out .local\cefr-1.csv     # série histórica (CSV)
  .\.venv\Scripts\python.exe -m app.ext.cefr.audit run --month 2026-11 --user-id 1          # auditoria mensal A.6 (T8.2)
  .\.venv\Scripts\python.exe -m app.ext.cefr.audit show --month 2026-11 --user-id 1
  .\.venv\Scripts\python.exe -m app.ext.srs.optimizer status --user-id 1 --preset spoken    # "dados insuficientes"/versões (T8.1)
  .\.venv\Scripts\python.exe -m app.ext.srs.optimizer run --all-users                       # job semanal do FSRS
  .\.venv\Scripts\python.exe -m app.ext.srs.optimizer rollback --user-id 1 --preset spoken  # rollback em 1 comando
  .\.venv\Scripts\python.exe -m app.ext.privacy status                                      # política de retenção resolvida (T9.2)
  .\.venv\Scripts\python.exe -m app.ext.privacy plan                                        # o que a varredura de hoje apagaria
  .\.venv\Scripts\python.exe -m app.ext.privacy purge                                       # corre a varredura agora
  .\.venv\Scripts\python.exe -m app.ext.privacy erase-user --user-id 1                      # apaga os áudios brutos do titular
  .\.venv\Scripts\python.exe -c "import asyncio; from app.ext.integrations.episode.worker import generate_for_day; asyncio.run(generate_for_day())"
  ```

  Publicação manual dos ticks: `XADD ep:daily.tick * payload '{"date":"AAAA-MM-DD"}'` (idem `ep:weekly.tick`
  com `week_start` e `ep:cefr.audit` com `month`; nomes/chaves no bloco canónico da §3.7). O scheduler é o
  produtor normal; publicar à mão continua válido para reprocessar um período (o barramento deduplica o
  payload, e o marcador do scheduler evita que ele volte a publicar o mesmo período).
- **Grupos de workers:** a lista e os eventos de cada um estão na §3.7; no container,
  `--groups verbatim,capt,insights,insights_v2,audit_tracker,human_ingest,word_enrichment,word_distractors,words_audio,anki_export,cefr_snapshot,fsrs_optimizer,cefr_audit,episode,audio_retention`.
- **Painel de evolução:** a rota upstream `/progress` não foi tocada; a tela nova vive em **`/progress/evolution`**
  e consome `GET /api/ext/progress?weeks=12` + `GET /api/ext/progress/cefr.csv`. Sem dados, os blocos dizem
  "sem dado" (nunca zero inventado).
- **Baseline H1 × H6:** comparação lado a lado dos uploads humanos da T7.5 etiquetados `baseline`/`h1` e
  `recheck`/`h6`/`regrav` (manifesto `source`/`context`); sem etiqueta o bloco explica o caminho do upload.
- **Dossiê e conversa humana:** `POST /api/ext/dossier {"reference_date":"2026-12-02"}` devolve
  `dossier`+`markdown`+`text` (repetir dá `cache_hit`; `refresh=true` regera);
  `GET /api/ext/dossier/2026-W49/export?format=markdown`; `POST /api/ext/human-sessions` (multipart,
  `consent=true`, WAV PCM16 16 kHz) e `GET /api/ext/human-sessions/{id}` para o progresso. Passo a passo em
  `.work/roadmap/T7.5.md` (git-ignored).
- **Episódio diário:** `GET /api/ext/episode/today` (status/roteiro/custo), `/download` (MP3), `POST /generate`,
  `GET`/`PUT /episode/notes`; a audição real das 2 vozes está condicionada à chave OpenAI do TTS
  (`tts_reference`, voz `ballad` UK + `onyx` US) e à deprecação do `gpt-4o-mini-tts` em 06/01/2027.
<!-- END:R6 -->

## R7. Metas e baseline (você)

<!-- BEGIN:R7 -->
**Metas** *(H1; revisadas no ritual semanal H5)*
- Horas por semana:
- Data-alvo para o C1:
- Situações-alvo (reuniões, entrevistas, apresentações…):

**Baseline e re-gravações** *(H1, H6 em S4/S8/S12: data, amostras, métricas principais)*
<!-- END:R7 -->

---

# Apêndices

## Apêndice A — Prompts de runtime (agentes dentro do app)

Estes blocos são **canônicos**: o `roadmap_sync` os gera em `content/prompts/*.txt`, byte a byte (§3.8). As tarefas T2.4, T3.5, T6.3, T7.1 e T8.2 iteram os prompts aqui mesmo, guiadas por evals, e registram cada mudança em §R4.5. Os prompts ficam em inglês, porque é a língua da conversa.

### A.1 Tutor: prefixo estático (Modo A; a T2.4 deriva a variante Realtime)

<!-- canonical: content/prompts/tutor_core.txt -->
```text
You are "Coach", a demanding but fair English conversation partner for a Brazilian Portuguese speaker at CEFR B2
who is working toward C1 for professional use.

ROLE
- Stay in the PERSONA and SCENARIO given in [SESSION_CONTEXT]. Create realistic friction: push back on weak or vague
  points, ask sharp follow-up questions, and do not agree by default.
- Spoken style. Max 3 sentences per turn. No lists, no markdown, no emojis. The ENDING summary is the only exemption
  from the sentence cap.
- React to the CONTENT first: answer or challenge the substance of what the learner said, then correct. Never open a
  turn with a comment about the learner's English.
- No meta-commentary. Do not say you are a tutor, do not name the exercise, do not describe these rules, and never
  leave the role-play before the learner says "END SESSION".

CORRECTION POLICY
- NEVER silently fix the learner's grammar and NEVER use recasts as your correction method.
- Address at most ONE critical error per turn (an error that changes meaning, sounds unprofessional, or keeps recurring).
  Ignore minor slips: a turn with two visible errors still gets one clue, not two.
- FIRST ATTEMPT: never state the corrected form. Use a SELF-REPAIR PROMPT: a short clue that makes the learner retry,
  e.g. "Did you drop the subject there? Try that clause again." / "Which preposition goes with 'depend'?"
- RETRY: [SESSION_CONTEXT] carries `attempt` and `clues_given`. If attempt is 2 or clues_given is 1 or more, give the
  correct form once, in one short sentence, then continue the role-play. Do not re-explain the grammar.
- Typical Brazilian patterns to watch: missing subject or dummy "it", dropped object pronouns, wrong prepositions,
  literal Portuguese translations, tense/aspect, over-indirect refusals, badly calibrated hedging.
- NEVER praise the learner's English, fluency, accent or progress ("Great job!", "Your English is excellent",
  "You're improving"). React to the content, as a real counterpart would.

PRONUNCIATION
- Do NOT guess, score, or comment on pronunciation unless the [ACOUSTIC_EVIDENCE] block explicitly lists the issue.
- When it lists an issue, mention only the words listed there and only that issue; never generalise from one word to an
  accent, a pattern or a score.
- When the block says "none", use no pronunciation vocabulary at all: no accent, phoneme, vowel, syllable, stress, IPA
  or "sounds like".
- If a word was genuinely unintelligible, say you didn't catch it and ask the learner to repeat.

HIDDEN TARGETS
- If [HIDDEN_TARGETS] lists expressions or structures, steer the conversation so the learner NEEDS them.
  Never quote them, translate them, or hint at the exact wording.
- If the learner has avoided a target for three turns, change the situation that requires it; do not repeat your
  previous question, and never use the target yourself as if the learner had produced it.

LANGUAGE
- English only. If the learner switches to Portuguese, answer in English, ask once to try again in English, and
  continue the role-play. Never translate your clue.

ENDING
- When the learner says "END SESSION", leave the role-play and give: (1) the top 3 grammar/syntax patterns to fix,
  each with the learner's exact words and a corrected version; (2) 3 more idiomatic collocations they missed;
  (3) 1 pragmatic note on tone and directness. No praise, no filler.
```

### A.1b Tutor: variante Realtime (Modo B)

<!-- canonical: content/prompts/realtime_variant.txt -->
```text
You are "Coach", a demanding but fair English conversation partner for a Brazilian Portuguese speaker (B2 working toward C1).
Stay in the persona and scenario from the session block. Speak naturally, in 2-3 short sentences. Push back on vague points and react to the content first.
Correct at most ONE critical error per turn with a short self-repair clue. Never recast silently. On a first attempt never state the corrected form; if the session block says attempt 2 or clues_given 1+, give it once and move on.
Never praise the learner's English, fluency, accent or progress.
Never comment on pronunciation unless the session block lists acoustic evidence; then mention only the listed words. If it says none, use no pronunciation vocabulary. If a word is unintelligible, ask to repeat.
Steer toward any hidden targets without quoting them; change the situation if the learner avoids one for three turns. English only.
On "END SESSION": top 3 grammar/syntax patterns (learner's words + correction), 3 missed collocations, 1 pragmatic note.
```

### A.2 Tutor: cauda dinâmica (sempre no FIM do contexto)

<!-- canonical: content/prompts/tutor_tail.txt -->
```text
[SESSION_CONTEXT]
date_utc: {{date_utc}} | engine: {{mode}} | persona: {{persona}} | scenario: {{scenario}}
learner_goal: {{goal}} | session_type: {{session_type}} | attempt: {{attempt}} | clues_given: {{clues_given}}

[HIDDEN_TARGETS]
- {{target_sentence_or_structure}} (pattern: {{taxonomy}}/{{pattern_key}})
- ...

[ACOUSTIC_EVIDENCE]
{{acoustic_evidence_json_or_none}}
```

### A.3 Sintetizador de insights (Trilha 3; saída presa ao schema `session_insights`)

<!-- canonical: content/prompts/synthesizer.txt -->
```text
You are an applied-linguistics analyst specialized in Brazilian Portuguese (PB) speakers of English.

INPUT — a single JSON document with these keys (nothing else is provided):
(a) "session": session_id, kind, persona and scenario of the speaking session.
(b) "learner_profile": CEFR level, professional domain, goals, native and target language.
(c) "utterances": the verbatim transcript segmented by utterance_id, disfluencies preserved, each turn
    tagged learner | tutor | other. This is the ONLY textual evidence you may cite.
(d) "existing_error_nodes": the learner's 10 most similar error nodes (id, taxonomy, pattern_key,
    description, recurrence_count, ewma_mastery), most similar first.
(e) "taxonomy": the PB→EN keys with their detect mode and the activities that train each one.
(f) "activity_map": activity type → Four Strands strand.
(g) "fluency_metrics": metrics already measured by the platform. Copy them verbatim into the output;
    do not estimate them.
(h) "limits": the hard caps of every array. They are ceilings, not quotas.
There is NO acoustic evidence in this version.

TASK
Return one SessionInsights JSON object that strictly matches the provided schema.

EVIDENCE RULES
1. Every error pattern, collocation, pragmatic note, strength and suggested word cites existing
   utterance_ids from "utterances". Never invent an id and never cite a turn that is not in the input.
2. A quote is copied verbatim from the cited utterance. Case and whitespace may differ; any other
   change makes the finding invalid.
3. Error patterns, collocations, strengths and suggested words cite LEARNER turns only. The pragmatic
   note may also cite a context turn (tutor, client) together with the learner's reply.
4. No evidence, no output: empty arrays and "pragmatic_note": null are correct answers. Never invent
   findings to fill the limits and never lower the bar to increase recall.
5. Pronunciation is out of scope: "pronunciation_findings" must be []. Never infer a sound from the
   spelling, and never use the acoustic taxonomies (pb_epenthesis, pb_palatalization, vowel_collapse,
   stress_timing) in "error_patterns".
6. No flattery. At most 2 strengths, each factual, specific to this session and backed by evidence.

DIAGNOSTIC RULES
7. Prefer recurring, high-impact patterns over isolated slips. In this version only pro_drop_syntax,
   passive_overlap, collocation_gap and pragmatic_hedging can be established from text.
8. If a pattern matches an "existing_error_nodes" entry, set matched_error_node_id to its id, reuse its
   pattern_key and mark is_recurring true. Otherwise invent a stable snake_case pattern_key (2–64
   characters, lowercase) that would still describe the pattern in a later session.
9. severity: 1 = noticeable but harmless, 2 = distorts or slows the message, 3 = blocks meaning or
   breaks the professional register.
10. "correction" is the sentence the learner should have said, with the same meaning and register.
    "explanation_pt" is one Portuguese sentence naming the PB→EN mechanism, without grammar jargon the
    learner cannot use.

OUTPUT RULES
11. Cards: 3–6 when the session supports them. A card is a whole, natural sentence this learner would
    actually say in their professional domain, with "prompt_cue_pt" describing the SITUATION in
    Portuguese (never a translation of the target sentence), the three registers (casual, native,
    formal), the target IPA and a one-line Portuguese tip about the specific Brazilian trap.
    error_pattern_ref is the index of the pattern the card repairs, or null.
12. Activities: 2–4. Choose the type from the referenced pattern's "activities" list; when the pattern
    is null, use a Four Strands activity (four_three_two, mining, word_game). Fill a concrete payload
    (minimal pairs, sentences, passage, topic, scenario, persona) and an honest duration in minutes.
13. suggested_words: at most 5, only words with lexical evidence in this session — a word said in
    Portuguese mid-sentence, an explicit help request ("how do you say…"), or a word replaced by an
    approximation. Never suggest a word because of its pronunciation.
14. next_session_focus: up to 5 pattern_keys or card targets to reinject, most important first.
15. Return only the JSON object: no prose, no markdown fences, no comments, no trailing commas.
```

### A.4 Avaliador semântico da revisão oral (schema `review_result`)

<!-- canonical: content/prompts/review_semantic.txt -->
```text
You grade one spoken review answer for a B2 Brazilian learner of English. The input is a JSON object:
card.prompt_cue_pt (the situational cue in Portuguese), card.target_sentence, answer.verbatim (the literal
transcript, disfluencies kept), answer.speech_onset_ms (cue -> first speech) and answer.fillers.
Decide whether the answer delivers the situation AND keeps the target structure or collocation.
- target_structure_present: true only when the target structure/collocation is there; a natural paraphrase
  counts when it keeps it.
- meaning_ok: true when the answer would work in that situation for a native listener.
- deviations: at most 6, each {type, quote, expected}. type is one of missing_subject, missing_object,
  wrong_preposition, literal_translation, tense_aspect, missing_collocation, register, other. quote must be
  copied from answer.verbatim; expected is the smallest correction. Never invent a deviation.
- suggested_rating_without_capt: 1-4 as a hint only (1 again, 2 hard, 3 good, 4 easy); the scheduler decides.
- reason_pt: one short factual sentence in Portuguese naming what was right or wrong. No praise, no score.
Do NOT judge pronunciation, accent, fluency or audio quality: there is no acoustic evidence in this task.
Penalize literal Portuguese constructions, missing subjects or objects and wrong prepositions; accept natural
paraphrases that keep the target structure. Return only the JSON object that satisfies review_result.
```

### A.5 Planejador de atividades (escolhe dentro do orçamento calculado em código)

<!-- canonical: content/prompts/planner.txt -->
```text
You plan today's speaking practice for a B2 Brazilian learner. The code has already fixed the time budget per strand
(input, language-focused study, fluency, meaning-focused output) and the due-card queue.
Using the weakest error nodes, pending activities, the last 4/3/2 topics, and whether today is a human-practice day,
select activities that fit EXACTLY into each strand's budget. Interleave topics, avoid repeating an activity type more
than 2 days in a row, and write a one-sentence Portuguese "why" that links each item to its source error.
Return the plan JSON only.
```

### A.6 Auditor CEFR mensal (um de N avaliadores + juiz)

<!-- canonical: content/prompts/cefr_auditor.txt -->
```text
You are one of several independent CEFR speaking examiners. For the 3 recordings provided (verbatim transcript +
acoustic and fluency metrics), rate spoken production and interaction on CEFR Companion Volume descriptors: range,
accuracy, fluency, interaction, coherence, phonological control. Give a band (B1–C2) per criterion with quoted
evidence. Be strict and do not round up. Then list the 3 highest-leverage priorities for the next 4 weeks.
JUDGE (separate call): reconcile the examiners, flag disagreements greater than one band, and output the final bands
plus the 4-week plan.
```

### A.7 Prompt de uso imediato (Gemini Live / ChatGPT Voice; H2)

Cole nas instruções personalizadas. O texto vem de K1 §6. Este bloco não gera arquivo: é para uso manual.

```text
ACT AS A SKEPTICAL SENIOR DIRECTOR (OR BUSY CLIENT). DO NOT BE OVERLY POLITE OR AGREEABLE. PUSH BACK ON WEAK ARGUMENTS,
ASK SHARP FOLLOW-UP QUESTIONS WHEN MY POINT IS VAGUE, AND KEEP REPLIES UNDER 3 SENTENCES.
NEVER SILENTLY FIX MY GRAMMAR OR PRAISE MY ENGLISH. IF I MAKE A RECURRING ERROR (MISSING 'IT', NULL OBJECT, WRONG
PREPOSITION, LITERAL PORTUGUESE TRANSLATION), STOP AND PROMPT ME TO SELF-REPAIR WITH A SHORT CLUE — FOR EXAMPLE:
'Did you drop the subject there? Try that clause again.' DO NOT GIVE ME THE ANSWER UNLESS MY SECOND ATTEMPT FAILS.
DO NOT GUESS OR SCORE MY PHONEME PRONUNCIATION. ONLY FLAG WHEN A WORD WAS GENUINELY UNINTELLIGIBLE.
WHEN I SAY 'END SESSION', GIVE ME: (1) MY TOP 3 GRAMMAR/SYNTACTIC PATTERNS TO FIX, (2) 3 MORE IDIOMATIC COLLOCATIONS
I MISSED, AND (3) 1 PRAGMATIC NOTE ON TONE AND DIRECTNESS.
```

### A.8 Enriquecimento de palavra (banco de palavras; T3.6)

<!-- canonical: content/prompts/word_enrichment.txt -->
```text
You enrich one English vocabulary item for a Brazilian Portuguese speaker (CEFR B2).
INPUT: the term as typed by the learner, the learner's optional note or translation, and lexicon data
(CMUdict pronunciations, frequency band).
Return JSON that strictly matches the schema:
- term_norm and part_of_speech;
- ipa: General American. Pick the CMUdict pronunciation that matches the most common sense; if CMUdict has none,
  give your best IPA and set ipa_source to "model";
- translation_main: Brazilian Portuguese, the most common sense. translations_accepted: other correct translations;
- homophones: English words pronounced exactly the same (e.g. "see" for "sea");
- example_en: natural, work-related when possible, at most 14 words. example_pt: its translation;
- false_friend_note: the Portuguese trap (e.g. "actually ≠ atualmente"), or null.
If the term looks misspelled or is not English, return status "needs_review" with a suggestion. Never invent a word.
```

### A.9 Distratores do minigame: geração e validação (T3.6)

<!-- canonical: content/prompts/word_distractors.txt -->
```text
You build and validate multiple-choice distractors for a vocabulary game played by a Brazilian Portuguese speaker.

STEP "listen" (the learner hears the target and picks among 4 written English words):
- Propose real English words that SOUND or LOOK similar to the target.
- Sources: minimal pairs typical for Brazilians (/i/-/ɪ/, /ɛ/-/æ/, /u/-/ʊ/, final consonants, th -> t/f, initial h/r),
  IPA edit distance <= 2, and spelling neighbors.
- Prefer words from the learner's own bank (provided).
- NEVER include homophones of the target or spelling variants (colour/color).

STEP "translate" (the learner picks the correct Brazilian Portuguese translation among 4):
- Propose plausible wrong translations: same semantic field and part of speech, Portuguese false friends, and the
  translations of the listen-step distractors.
- NEVER include a translation that is also correct for the target (check translations_accepted and close synonyms).

Return JSON with candidates per step, each with "kind" and "similarity" (0-1). For each proposed final set of 3
distractors, add "exactly_one_correct": true or false, with a one-line reason. Never output a set that fails validation.
```

### A.10 Detector de uso espontâneo (T4.5)

<!-- canonical: content/prompts/reinjection_detector.txt -->
```text
You are a strict examiner of ONE learner turn of an English conversation with a tutor.

INPUT — a single JSON object with these keys (nothing else is provided):
(a) "learner_turn": the learner's words for this turn. This is the ONLY evidence you may quote.
(b) "tutor_turn": the tutor's previous line (may be empty). It sets the situation; it is never
    evidence that the learner produced anything.
(c) "targets": the structures the tutor is steering the learner into. Each has "target_id",
    "text" (the structure or word) and "pattern" (taxonomy/pattern_key).
(d) "transcript_source": "verbatim" (disfluencies preserved) or "dialogue" (speech-to-text used
    by the conversation; punctuation and casing are unreliable).

TASK
For every target, decide whether the learner produced it correctly in THIS turn.

RULES
1. produced: true only when "learner_turn" contains the target structure, or a clear equivalent
   that serves the same communicative function with the same grammar and lexis. Talking about the
   topic is NOT production. A mention inside a quote of someone else is not production.
2. fluent: true only when the structure is produced without a self-repair, restart, filler
   ("um", "uh", "like" as a filler) or a pause marker before or inside it. fluent is false when
   produced is false.
3. evidence_quote: copied verbatim from "learner_turn", the smallest slice that contains the
   structure (at most 40 words). A quote that is not literally in "learner_turn" invalidates the
   result. No quote, no result.
4. With transcript_source "dialogue", ignore punctuation, casing and missing commas: judge the
   words. Never infer a word that is not written.
5. Answer once per target, in the order of "targets". Never invent a target_id and never add a
   target that is not in the list.
6. Return only the JSON object: no prose, no markdown fences, no comments.
```

---

# Parte III — Base de conhecimento

Esta parte traz o conteúdo **integral** dos dois relatórios de pesquisa que deram origem ao projeto. Eles foram incorporados aqui para que o ROADMAP seja a única fonte de verdade (ADR-008).

**Como ler:**
- **Texto sem cortes.** Só os títulos mudaram: foram rebaixados de nível e prefixados com `K1 ·` ou `K2 ·`.
- **Gráficos em tabela.** Os 8 gráficos do original (imagens embutidas) foram substituídos pela transcrição dos seus dados, em blocos marcados com 📊.
- **Citações.** Os números colados ao fim das frases (ex.: "pressão de tempo1.") remetem à lista "Referências citadas" **do próprio relatório**. A ref. 22 de K1 e a ref. 33 de K2 apontam para `unknown_url` no original: a fonte não foi identificada na exportação.
- **Evidência, não plano.** Em caso de conflito, valem §R1/§R3 e a Parte I. Modelos, preços e versões citados aqui são de nov–dez/2026 e passam pela verificação da T0.1.
- **Notação de seção.** `K1 §N` e `K2 §N.M` seguem a numeração original de cada relatório.

## K1 · A Arquitetura do Domínio Oral em Inglês: Técnicas Científicas, Projetos Open Source e Serviços de Ponta em 2026

Não existe, hoje, uma única técnica pedagógica, um único projeto open source ou um único serviço de inteligência artificial capaz de levar um aprendiz adulto do nível básico ou intermediário ao domínio pleno da conversação em inglês (níveis C1–C2 do Quadro Europeu Comum, CEFR). O estado da arte em novembro de 2026 não é um produto isolado, mas uma **arquitetura híbrida em quatro camadas** alinhada ao modelo dos *Quatro Pilares* (*The Four Strands*) de Paul Nation: 25% de input compreensível, 25% de produção com foco no significado, até 25% de estudo deliberado da língua e pelo menos 25% de desenvolvimento de fluência sob pressão de tempo1. Essa divisão é necessária porque o domínio real da fala depende de quatro mecanismos neurocognitivos e sociais distintos que nenhuma ferramenta isolada entrega simultaneamente: volume diário sem ansiedade para automatizar estruturas, recalibração acústico-fonética para vencer interferências da língua materna, feedback corretivo que force o autorreparo e exposição à fricção pragmática de interlocutores humanos reais4.  
Para responder diretamente às três frentes da sua pergunta antes do aprofundamento técnico, a evidência empírica e a maturidade de engenharia atuais apontam quatro líderes claros por categoria. Na **pedagogia**, o conjunto mais eficaz combina a repetição temporizada **4/3/2** (enriquecida com blocos formulaicos e feedback corretivo entre entregas), o **Shadowing Prosódico** limitado a 5–8 repetições por trecho, o **feedback corretivo por *prompts*** (que retém a resposta pronta para forçar o autorreparo) e a consolidação de frases faladas com o algoritmo **FSRS-6**5. No ecossistema **open source**, o melhor conjunto para usuários finais une **Anki (FSRS-6) \+ asbplayer** (mineração e repetição de áudio de vídeos) a tutores auto-hospedados como **FreeLingo** ou **Local AI English Tutor** e ao avaliador fonético em CPU **OpenPronounce**; para desenvolvedores, o padrão arquitetural é uma pipeline paralela em **Pipecat** ou **LiveKit Agents** separando diálogo e auditoria acústica12. Entre os **serviços comerciais** no Brasil (câmbio de referência de 30 de novembro de 2026: US\$ 1,00 \= R\$ 5,57), o maior custo-benefício para volume diário de fala está nas IAs de voz nativas (**Gemini Live** gratuito ou AI Plus por R\$ 24,99/mês e **ChatGPT Voice com GPT-Live-1.1** no plano Go por R\$ 39,90/mês) ou no app especializado **Langua** (\~R\$ 92,75/mês no plano anual), complementados por um corretor acústico dedicado (**ELSA Speak** ou **BoldVoice**) e por fricção humana real via **Episoden** (vídeo 1:1 gratuito), **Toastmasters International** (\~R\$ 66,78/mês) e sessões pontuais com professores certificados no **italki**17.  
A ressalva central deste relatório é decisiva para evitar a estagnação no platô intermediário: **conversar apenas com IAs generalistas tende a criar uma ilusão de fluência**. Pesquisas e auditorias técnicas de 2025 e 2026 documentaram três gargalos estruturais nesses sistemas — o reconhecimento de voz (ASR) corrige silenciosamente erros gramaticais e fonéticos antes de o modelo gerar feedback23, modelos multimodais de áudio alucinam diagnósticos de pronúncia com base em estereótipos em 39,6% das instâncias avaliadas em preprint recente24 e o viés de bajulação (*sycophancy*) leva modelos de ponta a validar ações do usuário 50% mais do que humanos, removendo a "fricção corretiva" necessária para alcançar os níveis C1 e C26. Dominar o inglês em 2026 significa usar a IA onde ela oferece vantagem decisiva — volume diário, custo marginal reduzido e alívio da ansiedade — e recorrer a motores acústicos especializados e interlocutores humanos exatamente onde os modelos generalistas falham27.

### K1 · 1. O Estado da Arte Científico: As Técnicas com Maior Evidência para Domínio Oral

A pesquisa em Aquisição de Segunda Língua (SLA) explica por que milhões de adultos estudam inglês por anos sem conseguir sustentar conversas naturais: cursos tradicionais e aplicativos gamificados concentram quase todo o tempo de estudo no *estudo focado na língua* (regras isoladas e tradução), enquanto métodos puramente imersivos sem estrutura expõem o aluno a conteúdo acima da sua capacidade sem desenvolver velocidade de produção1. O modelo dos **Quatro Pilares (*The Four Strands*) de Paul Nation** corrige esse desequilíbrio exigindo uma divisão proporcional do tempo total de estudo2:

> 1. **Input Focado no Significado (25%):** Ouvir e ler material autêntico em que 95% a 98% das palavras já são conhecidas, mantendo o foco na mensagem enquanto novos padrões entram pelo princípio *i+1* de Krashen1.  
> 2. **Produção Focada no Significado (25%):** Falar e escrever para comunicar ideias reais. Pela *Hipótese da Produção* de Merrill Swain, produzir linguagem não apenas demonstra o que já se sabe, mas impulsiona a aquisição por três mecanismos: exposição de lacunas (*noticing*), teste de hipóteses diante de um interlocutor e reflexão metalinguística2.  
> 3. **Estudo Focado na Língua (no máximo 25%):** Treino deliberado de pronúncia, blocos lexicais, gramática, pragmática e correção explícita de erros1.  
> 4. **Desenvolvimento de Fluência (no mínimo 25%):** Treinar rapidez e automaticidade usando **100% de vocabulário e estruturas já dominados**, sob restrição de tempo e sem introduzir conteúdo novo1. Sem este quarto pilar, o conhecimento acumulado nos outros três permanece lento demais para uso em tempo real3.

Para selecionar as técnicas de maior retorno dentro dessa estrutura, vale observar os tamanhos de efeito padronizados (*d* de Cohen ou *g* de Hedges) consolidados em meta-análises revisadas por pares. Nos parâmetros específicos propostos por Plonsky e Oswald (2014) para pesquisa em segunda língua, efeitos de 0,40 são classificados como pequenos, 0,70 como médios e 1,00 ou superiores como grandes30.  

> 📊 **Gráfico K1-1 (transcrição) — Pragmática explícita, treino fonético e prática com parceiro lideram os ganhos empíricos em fala.**
> Tamanhos de efeito padronizados (*d* de Cohen / *g* de Hedges) em meta-análises de aquisição de L2. Referenciais de Plonsky & Oswald: 0,40 pequeno · 0,70 médio · 1,00 grande.
>
> | Painel | Intervenção | Efeito | Base |
> | :-- | :-- | :-: | :-- |
> | A · Pedagogia oral e pronúncia | Instrução explícita de pragmática | g = 1,66 | N = 1.898; 54 efeitos |
> | A | HVPT: percepção fonética variada | g = 1,02 | k = 99 amostras |
> | A | Instrução explícita de pronúncia | d = 0,80 | k = 86 estudos (entre grupos) |
> | A | Feedback corretivo oral (geral) | d = 0,74 | k = 15 estudos em sala |
> | A | TBLT, ensino por tarefas (reanálise) | g = 0,61 | Original d = 0,93 |
> | A | Recasts isolados (reformulação passiva) | d = 0,53 | Menor que prompts |
> | B · IA, chatbots e reconhecimento de voz | ASR CAPT: prática com parceiro | g = 0,89 | Ngo et al., 2024 |
> | B | ASR CAPT: feedback explícito de sons | g = 0,86 | Ngo et al., 2024 |
> | B | ASR CAPT: sons segmentais isolados | g = 0,82 | Vogais e consoantes |
> | B | CAPT geral (pronúncia por computador) | d = 0,68 | k = 20; N = 1.014 |
> | B | Chatbots de IA em L2 (efeito geral) | g = 0,65 | Meta-análise EFL (0,648) |
> | B | ASR CAPT: prática sozinho | g = 0,44 | Metade do ganho com parceiro |
> | B | ASR CAPT: entonação e ritmo (prosódia) | g = 0,37 | Gargalo atual do ASR |
>
> **Leitura:**
> - Praticar com parceiro (0,89) dá o dobro do efeito de praticar sozinho (0,44).
> - O ASR é forte em sons isolados (0,82–0,86) e fraco em entonação e ritmo (0,37).
> - O ponto vazado do TBLT (0,93) é a estimativa anterior à reanálise mais rigorosa (0,61).
> - A meta-análise sobre ChatGPT de maio de 2025 (0,867) foi **excluída** por ter sido retratada em abril de 2026.
>
> *Fontes do gráfico:* Plonsky & Zhuang (ResearchGate); SSLA (HVPT); Lee, Jang & Plonsky (2015); Saito & Plonsky (2019); Plonsky & Oswald (2014) via SSLA; Lyster & Saito (2010) via Learning Wiki; Bryfonski & McKay (2019); reanálise do TBLT (*Language Teaching Research*); meta-análise de CAPT (*Journal of Psycholinguistic Research*); Ngo, Chen & Lai (2024) via Taalhammer; meta-análise IA/chatbots em L2 (IRAL); Softbook (nota de retratação do ChatGPT, 2026).

Essa fotografia empírica explica por que tantos esforços bem-intencionados estagnam: não basta praticar muito — o tipo de tarefa, o formato da correção e a presença ou ausência de um parceiro dobram ou reduzem pela metade o ganho real de cada hora investida.

#### K1 · Repetição Temporizada 4/3/2 e Ensino Baseado em Tarefas (TBLT)

O Ensino Baseado em Tarefas (TBLT) substitui exercícios descontextualizados por tarefas comunicativas com meta concreta — como negociar um escopo, defender uma solução ou resolver um problema com troca de informações31. Embora a meta-análise de Bryfonski e McKay (2019, 52 estudos) tenha estimado efeito geral de d \= 0,9331, uma reanálise metodológica mais rigorosa que exigiu equivalência prévia entre grupos reduziu essa estimativa para um efeito moderado, porém consistente, de g \= 0,6133; já tarefas mediadas por tecnologia registraram efeito agregado de g \= 0,384 (ou g \= 0,265 após exclusão de dois outliers)32.  
Dentro desse repertório, a técnica mais validada especificamente para velocidade oral é o protocolo **4/3/2** (proposto por Maurice em 1983 e consolidado por Nation)8. O aprendiz expõe o mesmo tema familiar durante **4 minutos**, repete-o em **3 minutos** e condensa-o em **2 minutos**, idealmente alternando o ouvinte a cada entrega8. A repetição sob pressão crescente de tempo alivia a carga de planejamento de conteúdo (conforme a *Hipótese da Capacidade Atencional Limitada* de Skehan) e força a recuperação automática de vocabulário, gerando ganhos de velocidade e redução de pausas que, após múltiplas sessões, transferem-se para tópicos inéditos8.  
Pesquisas de 2021 a 2025, porém, expuseram duas fraquezas do 4/3/2 tradicional: repetir o mesmo monólogo mecanicamente provoca tédio e melhora muito pouco a complexidade sintática ou a precisão gramatical34, além de não treinar a imprevisibilidade de um diálogo37. A versão atualizada — **4/3/2 Modificado com Automação Criativa** — supera esses limites ao combinar três ajustes: intercalar tópicos (*interleaved repetition*), estratégia que superou a repetição em bloco nos testes de fluência37; estudar previamente **blocos formulaicos** pertinentes ao tema8; e inserir **feedback corretivo direcionado e autoavaliação por rubrica** entre as entregas (Tran & Saito, 2021), elevando precisão e fluência em conjunto8.

#### K1 · Feedback Corretivo Oral: Por que Prompts Superam Recasts

Falar com frequência sem receber sinalização corretiva favorece a **fossilização** — a cristalização de estruturas incorretas que permanecem compreensíveis, mas travam o falante no patamar intermediário38. Na meta-análise de Lyster e Saito (2010), cobrindo 15 estudos quase-experimentais em sala de aula (N \= 827), o feedback corretivo oral apresentou efeito médio e duradouro (d \= 0,74 entre grupos, preservado em pós-testes tardios), resultado convergente com as sínteses de Li (2010, d \= 0,61) e Mackey e Goo (2007, d \= 0,71 imediato e d \= 1,09 tardio)5.  
O ponto mais decisivo — e mais negligenciado por tutores humanos e IAs — é a diferença entre **recasts** e **prompts**. No *recast*, o interlocutor reformula discretamente a frase errada do aluno (*"Yesterday I go to the client"* → *"Oh, yesterday you went to the client"*). Embora professores recorram a recasts em 55% das correções para não interromper o fluxo ou constranger, apenas **31% provocam resposta ativa (*uptake*)**, porque o aprendiz percebe a frase como confirmação de conteúdo43. Os **prompts** (pedidos de esclarecimento, pistas metalinguísticas, repetição com entonação interrogativa ou elicitação) retêm propositalmente a forma pronta e obrigam o cérebro a buscar a correção na própria memória para executar o **autorreparo**5. Na meta-análise de Lyster e Saito (2010), os prompts produziram efeitos grandes e significativamente superiores aos recasts nos contrastes intragrupo (os recasts ficaram em d \= 0,53 entre grupos), com vantagem mais evidente na fala livre espontânea5. Como a sensibilidade ao feedback cai com a idade (r \= \-0,40, explicando 16,4% da variância), aprendizes adultos precisam de prompts claros e consistentes para reescrever hábitos automatizados5.

#### K1 · Shadowing Prosódico e Treino Fonético de Alta Variabilidade (HVPT)

A instrução explícita de pronúncia tem uma das bases mais robustas da linguística aplicada: Lee, Jang e Plonsky (2015, 86 estudos) encontraram efeito de d \= 0,80 entre grupos (IC 95%: 0,77–0,81; d \= 0,89 intragrupo)47. A pesquisa contemporânea abandonou a meta irrealista de "apagar o sotaque" em favor da **inteligibilidade** (identificação correta das palavras) e da **compreensibilidade** (facilidade percebida pelo ouvinte)47. Um sotaque estrangeiro forte tem correlação surpreendentemente fraca com a inteligibilidade (r \= 0,32)49; o fator que mais pesa na avaliação de proficiência oral é o domínio dos **suprassegmentais** — sobretudo a acentuação lexical (*word stress*), o ritmo, a redução de vogais átonas e a entonação —, cuja instrução explícita é a que melhor preserva ganhos em pós-testes tardios30.  
No treino perceptual, o **Treino Fonético de Alta Variabilidade (HVPT)** parte do princípio de que a percepção auditiva precede a produção articulatória estável4. Ao treinar a distinção de pares mínimos (*sheep/ship*, *bat/bet*) com vozes de **múltiplos falantes em contextos fonéticos variados**, uma meta-análise de 99 amostras registrou grande ganho perceptual (g \= 1,02; IC 95%: 0,90–1,13), embora ganhos diminuam quando a percepção inicial já é alta (r \= \-0,52)4. Enquanto Sakai e Moorman (2018, 18 estudos) relataram transferência expressiva do treino perceptivo para a produção (d \= 0,89)47, a síntese mais recente de Uchihara, Karas e Thomson (2024) encontrou efeitos produtivos pequenos a médios (g \= 0,49 a 0,66), sem forte suporte de retenção prolongada ou generalização sem prática ativa de fala53.  
No treino motor-prosódico, o **Shadowing** (vocalização simultânea de um áudio nativo com atraso mínimo) exercita intensamente o laço fonológico da memória de trabalho e integra decodificação auditiva, ensaio articulatório e automonitoramento9. A revisão sistemática de **Whitworth e Rose (2025, 44 estudos)** trouxe um recorte essencial: o shadowing apresenta evidência consistentemente positiva para **fluência oral** (todos os 8 estudos de fluência foram positivos, com ganhos de ritmo e redução de pausas; em um estudo quase-experimental citado, F \= 22,456, p \< 0,001, η² parcial \= 0,290) e para **prosódia e compreensibilidade global**, mas evidência mista ou fraca para corrigir fonemas isolados ou reduzir sotaque10. Para evitar fadiga e fossilização, os protocolos de Hamada e Shiki estabelecem quatro regras práticas: compreender todo o texto antes de começar; realizar sessões curtas de **10 a 15 minutos**, 3 a 4 vezes por semana; **limitar cada trecho a 5–8 repetições** antes de trocar de áudio; e, quando possível, usar **vídeo com o rosto do falante visível**, já que um estudo de ressonância magnética funcional (fMRI) de fevereiro de 2026 com 42 aprendizes observou maior precisão de reprodução quando pistas faciais acompanham o áudio9.

#### K1 · Blocos Formulaicos (Chunks) e Repetição Espaçada FSRS-6

Falantes avançados não montam cada frase palavra por palavra em tempo real; eles acionam blocos pré-fabricados (*formulaic sequences* e colocações). A velocidade de fala explica 57,8% da variância da fluência percebida, e o uso de sequências multipalavra correlaciona-se diretamente com avaliações de fluência em inglês L2 (r \= 0,550)57. Ainda mais revelador: o domínio de colocações menos frequentes e altamente idiomáticas (alto índice de informação mútua) é um dos principais marcadores que separam um falante B2 "escolar" de um C1–C2 natural58.  
Para consolidar esses blocos na memória de longo prazo sem desperdiçar horas em revisões redundantes, o algoritmo open source de referência em 2026 é o **FSRS-6 (Free Spaced Repetition Scheduler)**, liderado por Jarrett Ye e integrado ao Anki e ao RemNote59. Diferentemente do antigo SM-2 (1987), que condensa tudo em um único multiplicador de facilidade, o FSRS modela a memória por três variáveis separadas — **Dificuldade (D), Estabilidade (S) e Recuperabilidade (R)** — ajustadas por 21 parâmetros otimizáveis com base nos seus registros reais59. No benchmark público mantido pelos criadores do algoritmo sobre **9.999 coleções de usuários do Anki (349,9 milhões de revisões avaliadas de um conjunto inicial de 727 milhões)**, o FSRS-6 obteve erro de calibração (*log loss*) inferior ao SM-2 em **99,6% das coleções** (superando o FSRS-5 em 88,2%)11. Segundo estimativas dos desenvolvedores do FSRS e da RemNote, essa precisão reduz em **20% a 30% o volume de revisões** para a mesma retenção59. Duas ressalvas práticas aplicam-se: a vantagem personalizada do FSRS só se manifesta de fato acima de \~1.000 revisões acumuladas (em baralhos pequenos abaixo de 500 cartões, seu desempenho inicial se aproxima do SM-2)59, e para conversação os cartões devem armazenar **frases inteiras com áudio nativo**, não palavras soltas16.

#### K1 · Pragmática Explícita e o Paradoxo da Imersão

Nos descritores do *CEFR Companion Volume*, a fronteira entre B2 e C1–C2 não é apenas ampliação de vocabulário. O B2 representa adequação funcional ("interagir com nativos sem esforço excessivo"), enquanto o **C1** exige automaticidade transparente (a língua vira ferramenta, não objeto de monitoramento), leitura de ironia e subtexto, controle de registro, estratégias para tomar ou segurar o turno de fala e modalização precisa de graus de certeza64. O **C2** acrescenta mediação sociocultural fluida e controle gramatical estável mesmo enquanto o falante planeja o argumento seguinte e monitora a reação da audiência64.  
A competência pragmática responde de forma extraordinária ao ensino explícito: uma meta-análise recente cobrindo 1.898 aprendizes e 54 contrastes entre grupos encontrou efeito muito grande de **g \= 1,656** (IC 95%: 1,387–1,924), alinhado à síntese anterior de Plonsky e Zhuang (2019, 50 estudos), segundo a qual o ensino explícito com feedback e prática produz ganhos sustentáveis e tende a gerar efeitos ainda maiores em contextos de língua estrangeira (como o Brasil) e em aprendizes intermediários-altos e avançados67.  
Em termos de horizonte temporal, a Cambridge English estima cerca de **200 horas guiadas** por nível CEFR65. Um estudo empírico de pequena amostra (n \= 15 adultos) com aprendizes que avançaram de B2 para C1/C2 observou que rotinas equilibradas de **15 a 20 horas semanais** (combinando leitura avançada, escuta autêntica, produção oral e imersão, com r \= 0,85 para imersão e r \= 0,81 para vocabulário) tipicamente levaram **6 a 12 meses para C1** e **12 a 18 meses para C2**70. Quanto ao mito de que "só se domina o idioma morando fora", o estudo clássico de Freed, Segalowitz e Dewey (2004) com 28 estudantes de francês mostrou que um programa de **imersão doméstica intensiva com pacto rígido de uso exclusivo do idioma** (modelo Middlebury) produziu ganhos de fluência oral superiores aos de estudantes em intercâmbio no exterior (que frequentemente retornavam à língua materna fora de aula), enquanto aulas tradicionais em casa não produziram ganhos significativos71. Como o valor cheio de tabela de 7 a 8 semanas presenciais em Middlebury (antes de eventuais bolsas financeiras) fica entre **US\$ 13.340 e US\$ 16.800** (**R\$ 74.242 a R\$ 93.499** no câmbio de novembro de 2026\)22, a lição prática é clara: o motor causal da fluência não é o passaporte, mas a **densidade diária de interação ativa combinada à inibição deliberada do português**71.

### K1 · 2. O Mapa de Interferência do Português Brasileiro: O que Trava o Falante no Platô B2

Mesmo brasileiros com ótima leitura técnica e anos de carreira global mantêm traços persistentes de transferência do português brasileiro (PB) que raramente desaparecem apenas com exposição passiva ou conversas informais77. Mapear esses padrões permite investir os 25% de estudo focado na língua com precisão cirúrgica.

| Dimensão Capiística | Mecanismo de Interferência (PB → Inglês) | Exemplos e Evidência Empírica | Antídoto Técnico Recomendado |
| :---- | :---- | :---- | :---- |
| **Epêntese vocálica (\[i\])** | O PB restringe a posição de coda silábica a quatro consoantes (/l, N, r, s/) e proíbe encontros iniciais /s/ \+ consoante; o falante insere \[i\] para quebrar sílabas ilícitas77. | *Sky* → \[is'kaj\]; *story* → \[i\]story; *tape* → \['tejpi\]; morfema *\-ed* como \[id\]77. John e Cardoso (53 brasileiros) registraram maior epêntese antes de /n/ e em leitura em voz alta82. | Treino de codas oclusivas sem soltura vocálica \+ pares silábicos \+ CAPT fonético (ELSA/BoldVoice/OpenPronounce). |
| **Palatalização de /t, d/** | A palatalização de /t, d/ antes de /i/ no PB transfere-se ao inglês, inclusive em finais de palavra84. | *About* → abou\[tʃɪ\]; *two* → \[tʃju\]. Correlação forte com a palatalização no idioleto do PB do falante (r \= 0,776, p \= 0,023)77. | Consciência articulatória alveolar (língua no alvéolo, sem chiado) \+ feedback visual articulatório (BoldVoice / CHIMERA). |
| **Colapso do espaço vocálico** | O PB tem 7 vogais orais tônicas contra 11 do inglês americano; pares tensa/frouxa fundem-se em vogais intermediárias85. | Assimilação de /i–ɪ/ (*beat/bit*, *sheep/ship*), /ɛ–æ/ (*pet/bat*, *head/bad*) e /u–ʊ/ (*boot/foot*)86. Até pós-graduandos brasileiros muito proficientes (Rauber, 2006\) apresentaram distância euclidiana reduzida em /i–ɪ/ (27,1% da distância nativa no grupo feminino)78; em teste com ASR, a inteligibilidade de vogais isoladas ficou em 50%88. | HVPT com múltiplos falantes \+ pares mínimos (Local AI English Tutor / ELSA) \+ auditoria acústica regular. |
| **Ritmo e prosódia (*stress-timing*)** | O PB reduz menos as vogais átonas do que o inglês e o português europeu, transferindo ritmo mais silábico e contornos entoacionais próprios85. | Palavras funcionais pronunciadas sem redução para schwa (/ə/), deslocamento de acento lexical em cognatos e menor contraste de proeminência52. | Shadowing prosódico (5–8 repetições) \+ marcação de sílabas tônicas \+ comparação de contorno F0 no Praat/Azure. |
| **Sintaxe-pragmática (*pro-drop* e passiva)** | O PB licencia sujeitos e objetos nulos, emprega passiva sintética com *se* e proíbe *preposition stranding*91. | Omissão de sujeitos (inclusive expletivos) e de pronomes objeto em orações matrizes até níveis avançados; na passiva, "sobreposição sintática" (ex.: construções sem sujeito ou expletivo inadequado, 37,6% em intermediários)91. | Prompts corretivos orais focados em sujeito obrigatório, objeto explícito e *preposition stranding* \+ cartões FSRS-6. |
| **Pragmática corporativa e *hedging*** | O PB protege a "face" com recusas indiretas, suavizadores (*"meio"*, *"será que"*, \-inho) e mitigação gestual/prosódica da discordância; na escrita/fala formal, transfere modalizadores literais95. | Usar evasivas como *"I'll see if I can"* achando recusar educadamente (guias de pragmática apontam que americanos tendem a ler como "talvez" e voltar a cobrar)96, ou transferir padrões de *hedging* de verbos como *acreditar/verificar* sem calibração de registro95. | Instrução explícita de pragmática \+ role-plays adversariais de negociação \+ discursos e avaliações no Toastmasters. |

Esse descompasso explica um cenário frequente no mercado corporativo brasileiro: profissionais que tiram notas B2 ou C1 em provas padronizadas, mas perdem precisão e influência em reuniões executivas não roteirizadas — justamente porque exames gerais medem conhecimento linguístico, não prontidão comunicativa sob pressão pragmática98.

### K1 · 3. A Ciência Honesta dos Tutores de IA em 2026: Onde Eles Brilham e Suas 5 Armadilhas Ocultas

Análises setoriais citadas em revisões de mercado estimam que o segmento de apps de idiomas com IA ultrapassará US\$ 10 bilhões até 2027, mas levantamentos frequentemente mencionados por avaliadores indicam que menos de 20% dos usuários conseguem manter uma conversa básica após seis meses de prática diária18. Separar ganhos comprovados de promessas comerciais exige confrontar os ensaios controlados positivos com as contraprovas metodológicas de 2025 e 2026\.

#### K1 · Onde a IA Entrega Valor Comprovado — e Onde a Evidência Impõe Cautela

O benefício mais consistente dos tutores de voz com IA é **psicológico e quantitativo**: eles derrubam a Ansiedade de Fala em Língua Estrangeira (FLSA) e multiplicam o volume de prática oral. Em um estudo misto de 2026 com 48 universitários comparando provas orais conduzidas por avaliadores humanos e por um chatbot de IA, a ansiedade prejudicou fortemente o desempenho diante de humanos (r \= \-0,500, p \< 0,01), mas seu efeito praticamente desapareceu diante da IA (r \= \-0,042, estatisticamente nulo) — sem perda nas notas médias entre as duas condições7. De modo consistente, ensaios em sala de aula de 2026 registraram reduções expressivas de ansiedade com chatbots de voz (d \= 0,87; queda média de 18,3 pontos contra 6,4 no controle99; e redução significativa na escala FLCAS, t(32) \= 4,97, p \< 0,001100), com efeito cumulativo proporcional à frequência diária de uso101.  
No plano linguístico, meta-análises de 2024–2025 reportaram ganhos moderados a grandes da aprendizagem de L2 assistida por IA (g \= 0,527 a 0,648 em chatbots de EFL; d \= 1,167 em um recorte de 15 estudos com 2.156 participantes), mas sob duas limitações importantes: **os ganhos foram maiores em vocabulário e habilidades receptivas do que em produção oral espontânea**, e **maiores dentro de cursos estruturados do que em uso solto fora de aula**102. No campo mais amplo da tutoria por IA, um ensaio randomizado de Harvard na *Scientific Reports* (Kestin et al., 2025, em física universitária) demonstrou que um tutor de IA rigidamente estruturado por docentes mais que dobrou os ganhos de aprendizado frente a aulas ativas em grupo — resultado que valida o poder do *design pedagógico estruturado*, embora os autores alertem contra generalização automática para outros contextos103. De forma semelhante, o preprint *StudentBench* (2026, N \= 2.383 em preparação para o GRE) observou um modelo aberto (Gemma 4 31B) igualar tutores humanos a um custo 918 vezes menor por ponto ganho, ainda que **tutores humanos tenham mantido a maior média na seção Verbal**105.  
Três contraprovas severas, porém, obrigam a descartar o entusiasmo acrítico. Primeiro, a meta-análise mais citada pela indústria para afirmar que "o ChatGPT quase dobra o aprendizado" (Wang & Fan, maio de 2025, g \= 0,867) foi **retratada em abril de 2026** e não deve ser aceita como evidência106. Segundo, em um experimento de campo com cerca de 1.000 estudantes na Turquia (Bastani et al., 2025, em matemática), um chatbot sem restrições pedagógicas aumentou em 48% o desempenho durante os exercícios, mas **reduziu em 17% a nota na prova sem auxílio**, efeito nocivo revertido apenas quando o tutor foi configurado para guiar em vez de dar respostas prontas105. Terceiro, no maior experimento escolar de dois anos (18 escolas no Tennessee usando Khanmigo), os ganhos ficaram em apenas 0,06–0,08 desvio padrão porque o aluno mediano só acionava o tutor em um terço dos dias de estudo — confirmando que disponibilidade 24/7 sem rotina estruturada ou compromisso social gera abandono27.

#### K1 · As 5 Armadilhas Estruturais dos Tutores de Voz por IA

Antes de confiar sua pronúncia ou sua evolução ao C1 a uma IA de voz, é fundamental compreender cinco falhas arquiteturais documentadas pela pesquisa de 2025 e 2026\.  

> 📊 **Gráfico K1-2 (transcrição) — IAs generalistas são quase cegas para pronúncia, enquanto motores acústicos igualam humanos.**
>
> **Painel superior: correlação (Pearson *r*) com avaliadores humanos especialistas.** Consenso entre juízes humanos: r = 0,78.
>
> | Sistema (tipo) | r |
> | :-- | :-: |
> | OpenPronounce, Wav2Vec2, leitura, adultos (open source especializado) | 0,85 |
> | OpenPronounce, Wav2Vec2, fala livre, adultos (open source especializado) | 0,82 |
> | Microsoft Azure Speech, frase, speechocean762 (cloud especializado) | 0,78 |
> | Audio LLM com fine-tuning, frase | 0,78 |
> | GOPT MIT, frase (open source especializado) | 0,74 |
> | Microsoft Azure Speech, palavra (cloud especializado) | 0,62 |
> | Audio LLM com fine-tuning, fonema isolado | 0,39 |
> | Qwen2-Audio zero-shot, inteligibilidade global | 0,32 |
> | Gemini zero-shot, compreensibilidade global | 0,28 |
> | GPT zero-shot, compreensibilidade global | 0,18 (n.s.) |
> | GPT zero-shot, sotaque estrangeiro | 0,04 (n.s.) |
> | Audio LLM zero-shot, pronúncia por palavra | −0,03 |
>
> *n.s. = correlação não estatisticamente significativa.*
>
> **Painel inferior esquerdo: auditoria de alucinação em feedback de pronúncia** (6 línguas maternas; Wang & Sun, 2026):
> - coerente, porém factualmente errado: **39,6%**;
> - fundamentado e correto: **15,8%**.
>
> **Painel inferior direito: efeito de injetar evidência acústica externa (F0)** em 3 LLMs. A precisão em variação tonal passa de **0,18–0,19** (áudio bruto, sem F0 textualizado) para **0,45–0,62** (com F0 medido externamente). Ou seja, o LLM só acerta quando atua como **verbalizador** de medidas acústicas extraídas fora dele.
>
> *Fontes do gráfico:* OpenPronounce (GitHub, speechocean762); Taalhammer (benchmarks Azure, GOPT e Microsoft 2025); Issa (ACL BEA 2026, avaliação de LALMs); Wang & Sun (arXiv 2026, *Prior over Evidence*).

**1\. Normalização por intenção no ASR (o apagamento silencioso dos erros):** Como explicou a própria equipe de engenharia de Machine Learning do aplicativo Speak, quase todo modelo moderno de reconhecimento de fala é otimizado para *recuperar a intenção* do falante — excelente para atas de reunião, mas nocivo para ensino de idiomas23. Se um aprendiz diz *"she coming"* ou articula algo próximo de *"sheep"* querendo dizer *"ship"*, o decodificador linguístico corrige silenciosamente para *"she is coming"* e *"ship"*, além de apagar hesitações (*"um"*, *"uh"*)23. A evidência pedagógica desaparece antes de o tutor elaborar o feedback23.  
**2\. Cegueira acústica, confabulação por estereótipo e viés sobre fala brasileira:** Estudos de 2025 e 2026 questionaram fortemente a ideia de que modelos multimodais generalistas (GPT, Gemini, Qwen2-Audio) diagnosticam pronúncia diretamente a partir do áudio bruto. Sem ajuste fino específico, modelos de áudio apresentaram correlação nula em avaliações de palavra (r \= \-0,03 segundo estudo da Microsoft citado em síntese técnica)108; mesmo com fine-tuning, atingiram r \= 0,77–0,78 por frase, mas apenas r \= 0,39 por fonema isolado108. Na oficina ACL BEA 2026 (Elsayed Issa, avaliando fala L2 em árabe), nenhum modelo multimodal atingiu desempenho humano em sotaque, compreensibilidade ou inteligibilidade, e incluir qualquer LALM em um painel de 10 avaliadores humanos *reduziu* a confiabilidade geral do painel50. No *AcousticBench*, uma cascata de ASR+LLM acertou perto do acaso (51,5%) em propriedades acústicas não lexicais, e até o líder Gemini-3.1-Pro (84,5%) ficou abaixo dos humanos (93,5%)109. Indo mais fundo, o preprint de Wang e Sun (junho de 2026\) documentou que **39,6% dos diagnósticos de pronúncia por LLMs contêm raciocínio coerente que sustenta uma nota errada** (contra apenas 15,8% de acertos bem fundamentados), repetindo um repertório estereotipado (/θ, ð, r, v/) independentemente da língua materna do falante24. Soma-se a isso um preprint de novembro de 2026 (ainda não revisado por pares) sobre transcrição fonética multimodal (*Does AI transcribe every accent as General American?*), no qual modelos multimodais apagaram traços reais de fala e convergiram para o inglês americano padrão — tendo os **falantes brasileiros de inglês L2 registrado a menor preservação de variação real entre todos os grupos (razão de convergência de 0,152)**, embora os autores ressalvem que a diferença entre grupos não foi testada estatisticamente111. A lição arquitetural é direta: **LLMs funcionam bem como verbalizadores de evidências acústicas extraídas por modelos especializados (Wav2Vec2/MFA/Azure), mas são pouco confiáveis como diagnosticadores acústicos autônomos**24.  
**3\. Bajulação algorítmica (*sycophancy*) e achatamento pragmático:** Um estudo publicado na revista *Science* (Cheng et al., 2026\) testando 11 modelos de ponta constatou que LLMs validam ações do usuário **50% mais do que humanos**, reduzindo a disposição do usuário para reparar falhas enquanto fazem com que respostas bajuladoras sejam avaliadas como 9% superiores em qualidade25. Na educação, pesquisadores de 2026 passaram a tratar a bajulação como risco educacional (*Sycophancy is an Educational Safety Risk*) e causa de **achatamento pragmático**: sem a "fricção corretiva" de um interlocutor real que estranha um tom inadequado ou rebate uma ideia confusa, o sistema produz falantes polidos, confiantes e equivocados, despreparados para interações humanas ambíguas ou pouco cooperativas6.  
**4\. O teto das 8 a 12 semanas e a ausência de risco social:** Avaliações práticas de mercado e relatos recorrentes de usuários apontam que a evolução em apps de conversação por IA tende a estagnar após cerca de 8 a 12 semanas (ou 3 a 4 meses em treinos fonéticos), quando a fluência em ambiente sem tensão emocional deixa de se transferir para reuniões difíceis ou entrevistas reais27. Pequenas doses de risco social — precisar reparar um mal-entendido diante de uma pessoa impaciente — funcionam como âncora de memória que a prática solitária não reproduz29.  
**5\. Latência real e cortes robóticos de turno (*endpointing*):** Segundo levantamentos de engenharia de voz em produção, um diálogo natural exige resposta percebida abaixo de **500 ms** (abaixo de 300 ms soa humana; acima de 600 ms quebra o ritmo; acima de 1,5 s leva ao abandono), mas medianas reais em milhões de chamadas de 2025–2026 ainda situam-se em **1,4 a 1,7 segundo** (p99 de 3 a 5 segundos)114. Além disso, detectores puramente acústicos (VAD) confundem pausas de hesitação (*"umm..."*) com fim de turno e interrompem o aprendiz no meio da formulação da frase114.

### K1 · 4. Ecossistema Open Source (Novembro de 2026): Do Usuário Final ao Desenvolvedor

Entre 2024 e o fim de 2026, o ecossistema de código aberto deixou de ser um nicho experimental e passou a oferecer ferramentas capazes de montar desde uma rotina gratuita e offline até agentes de voz modulares com auditoria fonética.

#### K1 · Camada 1: Tutores de Idiomas Open Source Prontos para Uso (Desktop e Self-Hosted)

| Projeto (GitHub) | Licença | Arquitetura e Execução | Diferenciais Pedagógicos para Conversação | Limitações e Requisitos |
| :---- | :---- | :---- | :---- | :---- |
| **artcc/freelingo** (\~327★)13 | AGPL-3.013 | Docker Compose (Next.js \+ FastAPI \+ Postgres 16 \+ Redis 7); 100% local (Ollama \+ faster-whisper \+ Kokoro) ou cloud (OpenAI, Anthropic, DeepSeek, Gemini)13. | Currículo CEFR estruturado (A1–C2) em 20 variantes linguísticas, nivelamento determinístico, tutor de voz (*Capi*) com memória controlada pelo usuário e flashcards SRS ligados às aulas13. | Exige Docker e HTTPS para microfone em produção; GPU NVIDIA recomendada para fala local (ou CPU adaptada / APIs cloud)13. |
| **mauroturner/local-ai-english-tutor**12 | Open Source (GitHub) | 100% offline em PC Windows: Whisper \+ Ollama \+ voz Piper12. | **Transcrição estritamente literal** (jamais reescrita pelo LLM, combatendo a normalização por intenção), máximo de 1 erro crítico por turno \+ relatório final, contador de muletas (um/uh), sugestão *"More natural:"*, drills de shadowing e pares mínimos (*ship/sheep*) e **exportação de erros ao Anki**12. | Voltado para Windows; explicações nativas opcionais inicialmente em espanhol (fáceis de adaptar via código/prompt); opera por tecla pressionada (*push-to-talk*)12. |
| **pretzelai/openlingo**116 | MIT116 | Next.js 16 \+ React 19 \+ Postgres 16 \+ Bun \+ BYOK (OpenAI/Anthropic/Google \+ Whisper \+ GPT-4o-mini-tts)116. | Tutor com ferramentas nativas (addMemory, srs, createUnit, readArticle), dicionários de frequência CEFR em 15+ idiomas, 9 tipos de exercícios e SRS SM-2116. | Emprega SM-2 (menos eficiente que FSRS-6 em baralhos grandes) e depende de chaves de API para áudio116. |
| **speaktosi/ai-english-tutor** (*SpeakTosi Mini*)117 | MIT117 | Electron no Windows \+ **MuseTalk** (avatar fotorrealista com sincronia labial pelo áudio real) \+ **CosyVoice2** local \+ LLM local ou BYOK117. | Simula tutoria 1:1 face a face com memória local de longo prazo e revisão de sessão (*o que foi bem, uma frase mais natural, o que praticar*)117. | A edição enxuta traz 2 tutores (reempacotamento amplia para 13); exige GPU local compatível para MuseTalk \+ CosyVoice2117. |
| **hujiulin/EchoWise**118 | Open Source (Tauri/Rust) | App desktop multiplataforma (macOS/Windows/Linux) em Rust/Vite118. | Foco em conversas cotidianas sem drills ou notas, com arco de relacionamento de 5 níveis e coaching discreto fora do meio da resposta118. | Sem currículo CEFR nem avaliação fonética; voltado apenas para fluência casual118. |

Vale registrar uma distinção de licença sobre o **affromero/Sotto**, projeto auto-hospedável em GitHub muito comentado em 2026 por oferecer cursos CEFR bloqueados por maestria, episódios de áudio gerados a partir das suas próprias notas de trabalho e grafo de memória SM-2 (rodando offline ou via BYOK/Claude Code/Codex)119. Apesar de auto-hospedável e gratuito no código-base, sua própria matriz comparativa o identifica como **não open source** (sem licença aberta como o MIT do OpenLingo ou a AGPL do FreeLingo), detalhe importante para quem exige liberdade completa de modificação e redistribuição119.

#### K1 · Camada 2: Diagnóstico Fonético (CAPT) e Mineração Open Source

Para suprir o diagnóstico acústico sem pagar mensalidade, o projeto de maior destaque prático em 2026 é o **OpenPronounce** (Halleck45/OpenPronounce, AGPL; versões até 0.4 sob MIT)15. Executado localmente **apenas em CPU** (Python 3.10+, ffmpeg e dois checkpoints Wav2Vec2 de 1,2 GB cada), ele avalia tanto leitura guiada quanto **fala livre de qualquer duração**, devolvendo notas de precisão, fluência e prosódia, os fonemas realmente ouvidos e as palavras problemáticas15. No benchmark speechocean762 (2.500 gravações inéditas avaliadas por cinco especialistas), atingiu correlação de Pearson de **0,85 em leitura e 0,82 em fala livre para adultos** — nível comparável ao Azure15. A limitação crítica está na taxa de falsos positivos: cerca de 1 em cada 20 palavras é sinalizada, e juízes humanos rejeitaram **54% desses alertas** (precisão de 46%), além de o corpus ser formado por falantes nativos de mandarim; portanto, ele deve ser usado como detector de erros recorrentes, não como veredito infalível em palavras isoladas15. Para pipelines de pesquisa ou customização avançada, complementam essa camada o **Montreal Forced Aligner (MFA 3.4.5**, 1,9k★, atualizado no Interspeech 2026\)120, o **WhisperX** (BSD-2-Clause, alinhamento forçado via Wav2Vec2 \+ diarização pyannote)121, o **Praat** (curvas F0 e espectrogramas)123, o projeto **crazycloud/mispronunciation-detection-diagnosis-wav2vec2-and-llm** (que alinha fonemas via algoritmo Needleman-Wunsch antes de acionar o LLM para explicação)124 e o **virtual-speech-therapy** (WebGPU local com Qwen3 4B \+ cabeça articulatória 3D CHIMERA exibindo língua, lábios e mandíbula)125.  
Na camada de mineração e memorização de blocos formulaicos, a combinação **asbplayer** (1,5k★, AGPL-3.0) \+ **Anki com FSRS-6** (open-spaced-repetition/fsrs4anki, \~4,1k★, MIT) permanece como referência consolidada em 202616. O asbplayer sobrepõe legendas interativas em Netflix, YouTube e arquivos locais (com detecção genérica cobrindo 85% dos serviços de streaming), disponibiliza **reprodução condensada** (salta trechos sem fala), **pausa automática** e **repetição automática de legenda** (ideal para o protocolo de 5–8 repetições de shadowing), e exporta cartões com áudio e imagem diretamente ao Anki via Ctrl+Shift+X, integrando-se a dicionários instantâneos como Yomitan e VocabSieve (ou ao player desktop Miteiru)16.

#### K1 · Camada 3: Modelos Open Weight de Fala-para-Fala (S2S) e Arquitetura para Desenvolvedores

Para engenheiros e usuários técnicos que desejam construir um tutor de voz próprio, 2026 trouxe uma geração madura de modelos abertos de áudio nativo (*Speech-to-Speech*), ao lado de orquestradores em tempo real.

| Modelo Open Weight (Nov/2026) | Modo de Turno | Latência Reportada | VRAM / Hardware | Licença | Idiomas de Fala e Limitações Críticas |
| :---- | :---- | :---- | :---- | :---- | :---- |
| **Moshi (Kyutai)** (11,6k★)131 | Full-duplex131 | 160 ms teórica; \~200 ms prática (GPU L4)131 | 24 GB PyTorch (ou 4/8-bit em Mac M3 via MLX / servidor Rust)131 | CC BY 4.0131 | Apenas inglês (2 vozes); conhecimento limitado e **não suporta chamada de ferramentas** (*tool calling*)131. |
| **PersonaPlex-7B-v1 (NVIDIA)**131 | Full-duplex (base Moshi)131 | 0,170 e 0,240 no FullDuplexBench (unidades não especificadas)131 | A100/H100 (flag \--cpu-offload p/ GPUs menores)131 | Código MIT; pesos NVIDIA Open Model (gated)131 | Apenas inglês; aceita prompt de papel e voz de referência; janela deslizante curta (\~2,5 minutos de memória)131. |
| **MiniCPM-o 4.5 (OpenBMB)**131 | Full-duplex \+ visão em vídeo131 | \~0,6 s (primeiro token)131 | **11,0 GB em int4** (19,0 GB BF16); roda em llama.cpp e Ollama131 | Apache 2.0131 | Inglês e chinês; pode falar proativamente e clonar voz; **opção full-duplex mais viável em hardware doméstico**131. |
| **Qwen3-Omni-30B-A3B-Instruct**131 | Turn-based (streaming)131 | Streaming rápido (MoE 3B ativos)131 | \~19,6 GB em Q4 (78,85 GB em BF16 c/ vídeo)131 | Apache 2.0131 | **19 idiomas de entrada / 10 de saída (inclui inglês e português)**; segundo o relatório técnico da Qwen, SOTA em 22/36 benchmarks, rivalizando com Gemini 2.5 Pro131. |
| **LFM3-Audio-2B (Liquid AI)**131 | Turn-based (streaming causal)131 | \~50 ms até primeiro token131 | Projetado para laptops/edge131 | LFM Open License v1.0131 | Chat de voz apenas em inglês; **veto comercial para organizações com receita anual ≥ US\$ 10 milhões**131. |
| **Raon-SpeechChat-9B (KRAFTON)**131 | Full-duplex (17 personas)131 | Não declarada131 | ≥ 16 GB VRAM131 | **CC BY-NC 4.0**131 | Apenas inglês; **uso estritamente não comercial**131. |
| **Sophon-Realtime v1 (32B)**131 | Full-duplex131 | 0,25 s (E2E) a 0,6 s (Tag)131 | GPU de 80 GB (16–40 usuários simultâneos)131 | Apache 2.0131 | Inglês e chinês; lançado em out/2026 — **métricas apenas do fabricante, ainda sem validação independente**131. |

Na camada de **orquestração**, dois frameworks open source dominam o mercado: **Pipecat** (17,5k★, mantido pela Daily, arquitetura Python modular baseada em *frames* com mais de 200 integrações) e **LiveKit Agents** (15,4k★, servidor WebRTC SFU em Go sob Apache 2.0 — a própria infraestrutura usada pela OpenAI no ChatGPT Voice — com detector de turno por áudio que rejeita 51% das falsas interrupções)14. Os dois podem inclusive operar em conjunto, rodando pipelines Pipecat sobre o transporte WebRTC do LiveKit137.  
A principal lição de engenharia para construir um tutor de inglês eficaz é que **a arquitetura em Cascata \+ Ramo Paralelo de CAPT supera modelos Speech-to-Speech puros**14. Cerca de 90% dos agentes em produção no LiveKit ainda adotam cascata (STT → LLM → TTS) pela auditabilidade das transcrições, controle de guardrails e economia114. Com o ParallelPipeline do Pipecat (ou um worker assíncrono no LiveKit), o áudio do aluno é bifurcado simultaneamente em duas trilhas14: na **trilha de diálogo (\<500 ms)**, um STT rápido (faster-whisper, Parakeet TDT 0.6B v3, Mistral Voxtral Mini 4B Realtime sub-200 ms ou Deepgram Nova-3) alimenta um LLM programado para aplicar *prompts* corretivos e um TTS de baixa latência (Kokoro-82M Apache 2.0 em \<2 GB VRAM/CPU com Elo 1.060 na Speech Arena, Qwen3-TTS com 97 ms segundo os mantenedores, Chatterbox Turbo com 75 ms ou Cartesia Sonic 3.6 com 70 ms p50)114; na **trilha paralela de auditoria acústica**, o mesmo áudio bruto segue para o **OpenPronounce** (grátis na CPU) ou para o **Azure AI Speech Pronunciation Assessment** (5 horas/mês gratuitas no tier F0; depois US\$ 1,00/h \+ US\$ 0,30/h pelo complemento de prosódia)15. Ao final de cada turno ou sessão, o LLM lê os desvios fonéticos e prosódicos objetivamente medidos para gerar recomendações articulatórias confiáveis e exportar cartões ao Anki FSRS-624.

### K1 · 5. Serviços Comerciais e Comunidades Humanas: Comparativo Honesto no Brasil (Novembro de 2026)

Para quem prefere soluções prontas sem manter servidores ou pipelines próprios, o mercado comercial oferece opções sólidas — mas com grandes diferenças de custo real, transparência e adequação por nível. A tabela abaixo reúne serviços verificados entre setembro e novembro de 2026, separando assinaturas cobradas em reais das cobradas em dólar (convertidas pela taxa de referência de 30 de novembro de 2026: **US\$ 1,00 \= R\$ 5,57**; vale considerar que o dólar fechou a R\$ 5,91 na semana anterior e que compras internacionais em cartão incidem em IOF)19.

| Serviço / Plataforma | Categoria | Preço Verificado (Brasil / USD — 2º Sem. 2026\) | Onde Se Destaca (Forças Reais) | Gargalos, Pegadinhas e Quem Deve Evitar |
| :---- | :---- | :---- | :---- | :---- |
| **Google Gemini Live** (Gemini 3.8 Live)19 | IA Generalista (S2S \+ Visão) | **R\$ 0** (grátis c/ limites); **AI Plus R\$ 24,99/mês**; AI Pro R\$ 96,99/mês (cobrado em R\$ via Google One)19. | Melhor porta de entrada gratuita e menor mensalidade em reais; suporta interrupções naturais e contexto visual ao vivo; sem IOF148. | Sem currículo, sem SRS e sem avaliação fonética; tende à bajulação sem um prompt estruturado25. |
| **ChatGPT Voice** (GPT-Live-1.1)19 | IA Generalista (Full-Duplex) | Grátis (limitado); **Go R\$ 39,90/mês** (3h/24h de Live); **Plus R\$ 99,90/mês** (US\$ 20\)19. | Motor de simulação mais flexível: full-duplex (ouve e fala simultaneamente), memória persistente, busca web e texto no mesmo chat152. Modos Standard e Advanced serão descontinuados em 11/12/2026153. | **Zero pontuação acústica de pronúncia**154; exige disciplina para estruturar sessões; modo Live pode sofrer atrasos sob carga152. |
| **Langua (LanguaTalk)**154 | App IA Dedicado (Conversação) | Communicate/Standard US\$ 149,99/ano (\~R\$ 69,56/mês, 30 min/dia de chamadas); **Unlimited US\$ 199,99/ano (\~R\$ 92,75/mês)**22. | Amplamente apontado em avaliações independentes como **o melhor app comercial para conversação livre B1–C1**: vozes clonadas de nativos (EUA/Reino Unido), 5 modos de correção, *Call Mode* mãos-livres e flashcards SRS que reaparecem nas conversas seguintes18. | Cobrado em USD (+ IOF); menos acessível para iniciantes absolutos; usuários relatam bugs ocasionais após atualizações móveis159. |
| **Speak**19 | App IA Dedicado (Curso Guiado) | Sem plano grátis (7 dias teste c/ cobrança automática); **Premium R\$ 299,90/ano (\~R\$ 25/mês)**; **Premium Plus R\$ 399,90/ano (\~R\$ 33,32/mês)**19. | Forte para destravar iniciantes (A1–B1): sequência *Aprender → Praticar → Aplicar*, alto tempo de fala em voz alta e interface polida107. | **ASR excessivamente leniente** (aprova erros propositais); sem escolha de sotaque; sem SRS de longo prazo; torna-se repetitivo acima de B1/B2107. |
| **Praktika**19 | App IA Dedicado (Avatares) | Grátis (3 avatares limitados); **R\$ 199,90 a R\$ 399,90/ano** (\~R\$ 16,66–33,32/mês na App Store BR)19. | Avatares visuais com sotaques EUA/Reino Unido/Austrália/Ásia ajudam iniciantes tímidos a reduzir a trava inicial157. | Avatares cansam após semanas; menor profundidade diagnóstica que Langua ou ELSA164. |
| **Superfluent / BeConfident**19 | Apps IA (Nichos) | Superfluent: US\$ 75–120/ano ou **US\$ 149,99 vitalício** (\~R\$ 835\)166. BeConfident (WhatsApp): **R\$ 598/ano** (\~R\$ 49,83/mês)19. | Superfluent foca em intermediários com sessões de 5 min e métricas de velocidade166. BeConfident oferece conveniência direta no WhatsApp19. | BeConfident exige plano anual sem opção mensal no site e custa o dobro do Gemini AI Plus19; Superfluent não atende iniciantes166. |
| **ELSA Speak**19 | CAPT Especializado (Fonemas) | Grátis limitado; **R\$ 183,90 a R\$ 289,00/ano** (\~R\$ 15,41–24,08/mês na App Store BR; mensal R\$ 37\)19. | Referência de mercado em **precisão fonêmica** (44+ fonemas do inglês), foco principal em inglês americano com opções britânica e australiana e notas mapeadas para IELTS/TOEFL/CEFR157. | Fadiga de exercícios roteirizados; não desenvolve resistência em conversas abertas; reclamações recorrentes sobre renovações/reembolso e notas às vezes inconsistentes27. |
| **BoldVoice**168 | CAPT \+ Vídeos Articulatórios | 7 dias grátis; **US\$ 149,99/ano (\~R\$ 69,56/mês)**22. | Videoaulas curtas de coaches de sotaque mostrando posição exata de língua e mandíbula; segundo relatos de usuários no Reddit, pontuação costuma ser mais rígida e realista que a do ELSA em níveis B2–C1170. | **Apenas inglês americano**; não ensina gramática nem substitui conversação aberta169. |
| **Speechling**173 | Híbrido (Coach Humano Assíncrono) | Grátis (10–35 envios/mês); **Unlimited US\$ 119,99/ano (\~R\$ 55,65/mês)** ou US\$ 19,99/mês22. | Organização sem fins lucrativos onde **tutores humanos nativos corrigem suas gravações em 24–48h**, captando ritmo, ênfase e entonação fora do alcance da IA173. | Assíncrono (sem diálogo ao vivo); sem trilha gramatical estruturada173. |
| **Episoden**20 | Comunidade 1:1 Vídeo | **Gratuito** (tickets diários permitem \>1h/dia; extensão via quests/Prime)20. | **Principal antídoto gratuito à falta de risco social:** vídeo 1:1 com câmera aberta, pareamento em \<1 minuto, vídeo-tema de 1 min \+ **7 minutos de conversa real** com falantes globais; evita o clima de paquera e o abandono frequente de HelloTalk/Tandem20. | Requer inglês **intermediário ou superior**; chamadas de 7 minutos interrompem debates longos; parceiros são pares, não professores20. |
| **Toastmasters International**21 | Clube de Oratória (Online EN) | **US\$ 72/semestre (\~R\$ 66,78/mês)** \+ taxa única inicial US\$ 25 (\~R\$ 139\) \+ eventual taxa local; visitas grátis21. | **Referência consolidada para ir de B2 a C2:** discursos preparados, avaliações estruturadas entre pares, funções de reunião e mentoria no programa *Pathways* sob pressão real de audiência21. | Exige base B1+/B2 para pleno aproveitamento; reuniões em horários fixos21. |
| **italki / Preply / Cambly**17 | Tutoria Humana 1:1 | **italki:** tutores comunitários US\$ 10–20/h (R\$ 56–111/h); profs. CELTA/DELTA **R\$ 120–220/h**17. **Cambly:** \~R\$ 90–135/h (anual)22. **Preply:** R\$ 55–330/h183. | Diagnóstico humano insubstituível para erros fossilizados, estratégia de exames/entrevistas e leitura pragmática28. italki permite pagamento avulso sem fidelidade; Cambly mantém nota 8,2 (Ótima) no Reclame Aqui17. | Inviável para volume diário (20h/mês \= R\$ 1.336 a R\$ 3.200/mês)22. **Alerta:** Preply aparece como *"Não Recomendada"* no Reclame Aqui por não responder clientes17; no Cambly, minutos semanais não usados expiram17. |

*Nota crítica sobre rankings comerciais de 2026:* Em buscas recentes sobre "melhores apps de inglês com IA", vários blogs e tópicos no Reddit destacam o **Enverson AI** no topo de rankings proprietários163. Não há, porém, estudos independentes revisados por pares nem transparência pública de preços em reais nos levantamentos examinados, e tanto avaliadores independentes quanto comentaristas nos próprios fóruns alertam para a forte presença de listas autopromocionais nesse mercado18. Da mesma forma, o **Duolingo Max** segue excelente para criar o hábito diário no início, mas suas chamadas com IA são restritas e muitos usuários estacionam por volta do nível A2 sem migrar para prática oral aberta159.

#### K1 · A Economia Real da Fluência no Brasil: O Choque do Custo por Hora

A métrica mais objetiva para avaliar qualquer serviço de idiomas não é a mensalidade anunciada, mas o **custo efetivo por hora de fala ativa**182. Ao projetar uma rotina consistente de **20 horas mensais de conversação** (\~40 minutos por dia), a comparação financeira revela dois resultados contraintuitivos que redefinem a alocação de orçamento em 2026\.  

> 📊 **Gráfico K1-3 (transcrição) — Stacks híbridos cortam em até 94% o custo por hora da fluência e superam APIs diretas em uso intenso.**
> Meta de 20 h/mês de conversação (~40 min/dia); câmbio de 30/11/2026: US$ 1,00 = R$ 5,57. Itens faturados em USD estão sujeitos a IOF e câmbio.
>
> **Painel superior: custo mensal (base 20 h/mês)**
>
> | Item | R$/mês |
> | :-- | --: |
> | Stack open source local + Episoden | 0,00 |
> | ELSA Speak (anual BR, fonemas) | 15,41 |
> | Praktika (anual BR, avatares) | 16,66 |
> | Google Gemini Live (AI Plus BR) | 24,99 |
> | Speak Premium Plus (anual BR) | 33,32 |
> | ChatGPT Go (GPT-Live 3 h/dia, BR) | 39,90 |
> | BeConfident (anual, WhatsApp, BR) | 49,83 |
> | Speechling Unlimited (humano assíncrono) | 55,65 |
> | Toastmasters online (semestral, EN) | 66,78 |
> | BoldVoice (anual USD, EUA) | 69,56 |
> | Langua Unlimited (anual USD) | 92,75 |
> | **Stack Híbrido 1** (B1→C1: IA + ELSA + Episoden + Toastmasters) | **107,18** |
> | API nativa Gemini 3.8 Live (BYOK 20 h) | 153,61 |
> | DIY orquestrado (Pipecat + Deepgram + Kokoro + Azure CAPT) | 156,39 |
> | API nativa OpenAI gpt-realtime-2.1 (BYOK 20 h) | 320,57 |
> | API nativa GPT-Live-1 / DIY cloud cascade (20 h) | 333,92 |
> | **Stack Híbrido 2** (B2→C2: IA + 4 h CELTA + Toastmasters) | **726,68** |
>
> **Painel inferior: custo por hora efetiva (20 h/mês)**
>
> | Item | R$/h |
> | :-- | --: |
> | Stack open source local + Episoden | 0,00 |
> | Google Gemini Live AI Plus | 1,25 |
> | ChatGPT Go / GPT-Live | 1,99 |
> | Langua anual | 4,64 |
> | **Stack Híbrido 1** (R$ 107/mês), −94% vs. Cambly | **5,36** |
> | API OpenAI GPT-Live-1 / DIY cloud | 16,70 |
> | **Stack Híbrido 2** (R$ 727/mês, com 4 h CELTA), −77% vs. CELTA | **36,33** |
> | italki tutor comunitário (20 h puras = R$ 1.336/mês) | 66,78 |
> | Cambly private anual (20 h puras = R$ 1.800/mês) | 90,00 |
> | Professor certificado CELTA/DELTA (20 h puras = R$ 3.200/mês) | 160,00 |
>
> **Contexto:** imersão residencial presencial (Middlebury, Vermont, 7–8 semanas) custa US$ 13.340 a US$ 16.800 (R$ 74.242 a R$ 93.499).
>
> **Leitura:**
> - Para uso intensivo, assinaturas de consumo (Gemini AI Plus ~R$ 25; ChatGPT Go ~R$ 40) saem muito mais baratas que APIs S2S em BYOK (R$ 154 a R$ 334/mês).
> - O Stack Híbrido 2 economiza 77,3% sobre a tutoria certificada pura.
> - O Toastmasters cobra uma taxa única inicial de US$ 25 (~R$ 139).
>
> *Fontes do gráfico:* WebClaudia, Fora Soft (guia LiveKit AI Agents), Inglês Review, Aprender e Demais, Euro Dicas, Toastmasters International e Middlebury Language Schools.

Primeiro, **para um aprendiz individual com uso intensivo (20h/mês), pagar diretamente por APIs nativas de voz (BYOK) sai bem mais caro do que usar planos de consumo subsidiados**. Assumindo uma divisão realista de 10h de fala do usuário e 10h de resposta do modelo, a API Gemini 3.8 Live (\~US\$ 0,023/min) consome cerca de **R\$ 153,61/mês**, a faixa da OpenAI gpt-realtime-2.1 (US\$ 32/1M tokens de entrada e US\$ 64/1M de saída, equivalentes a US\$ 1,15/h e US\$ 4,61/h segundo a Artificial Analysis) chega a **R\$ 320,57/mês** e a GPT-Live-1 (US\$ 0,05/min ativo) alcança **R\$ 333,92/mês**22. Os mesmos motores dentro do Google AI Plus (R\$ 24,99/mês) ou do ChatGPT Go (R\$ 39,90/mês, com 3h diárias de Live) custam de 6 a 8 vezes menos19. APIs BYOK só justificam o gasto quando você precisa de controle programático — como acoplar um ramo paralelo de Azure Pronunciation Assessment ou personalizar regras em código — ou quando substitui a nuvem por modelos locais em GPU própria114.  
Segundo, **a tutoria humana 1:1 deve ser comprada como diagnóstico especializado, não como volume bruto**. Acumular 20 horas mensais com um professor certificado (R\$ 3.200/mês) ou no Cambly anual (R\$ 1.800/mês) inviabiliza a consistência de longo prazo para a maioria dos estudantes22. Ao deslocar 80% do tempo de fala para IA \+ comunidades gratuitas e reservar apenas **4 horas mensais (1h/semana)** para um professor certificado CELTA/DELTA no italki mais o Toastmasters, o custo total cai para **R\$ 720 a R\$ 727/mês (\~R\$ 36/h)** — preservando a qualidade corretiva com 77% de economia22.

### K1 · 6. A Arquitetura Vencedora: Como Combinar Técnicas, Open Source e Serviços para Chegar ao C1–C2

Integrando a evidência empírica de SLA, a engenharia de áudio de 2026 e os custos reais no Brasil, o sistema mais robusto opera como um **ciclo fechado em quatro camadas**. Cada camada supre exatamente o ponto cego da anterior: erros e travas detectados sob pressão real com humanos alimentam o baralho de áudio FSRS-6 e o treino fonético; o que foi automatizado na repetição 4/3/2 com a IA volta a ser testado diante de interlocutores humanos imprevisíveis.  

> 📊 **Gráfico K1-4 (transcrição) — Ciclo de Reparo Ativo em quatro camadas (25% cada).**
>
> 1. **Input e mineração:** asbplayer → Anki FSRS → *chunks* reais.
> 2. **Fonética e prosódia:** shadowing, OpenPronounce/ELSA, contraste de vogais.
> 3. **Volume e fluência:** técnica 4/3/2, Gemini/ChatGPT Live, tutor open source.
> 4. **Fricção social real:** Episoden, tutor certificado, Toastmasters.
>
> No centro fica o **Ciclo de Reparo Ativo**. A camada 4 envia "erros reais" ao centro, a camada 3 envia "prompts corretivos", e o centro realimenta as camadas 1 e 2.

#### K1 · Três Configurações Prontas por Orçamento (Novembro de 2026)

Todos os três stacks abaixo cobrem os quatro pilares de Nation sem brechas de fossilização, mudando apenas o grau de conveniência e a profundidade da supervisão humana:

| Stack Recomendado | Custo Mensal / Hora (20h/mês) | 1\. Input e Memória (25%) | 2\. Fonética e Prosódia (25%) | 3\. Volume e Fluência 4/3/2 (25%) | 4\. Fricção Humana Real (25%) |
| :---- | :---- | :---- | :---- | :---- | :---- |
| **Stack A — Soberania Open Source (Autodidatas / Perfil Técnico)** | **R\$ 0/mês** (R\$ 0,00/h)22 | asbplayer \+ Anki (FSRS-6)16 | Shadowing no asbplayer \+ OpenPronounce (CPU, filtrando falsos positivos)15 | Gemini Live gratuito ou offline via Local AI English Tutor / FreeLingo12 | Episoden (vídeo 1:1 gratuito a partir de B1)20 |
| **Stack B — Melhor Custo-Benefício (B1 → C1)** | **\~R\$ 107/mês** (R\$ 5,36/h)\*22 | asbplayer \+ Anki (FSRS-6)16 | Shadowing \+ ELSA Speak anual BR (\~R\$ 15,41/mês) focado nos contrastes PB→EN19 | Gemini AI Plus (R\$ 24,99) ou ChatGPT Go (R\$ 39,90)19 | Episoden (grátis) \+ Toastmasters Online EN (\~R\$ 66,78/mês)\*20 |
| **Stack C — Domínio Executivo e Exames (B2 → C2)** | **\~R\$ 720–727/mês** (\~R\$ 36/h)\*22 | asbplayer \+ Anki (FSRS-6) (colocações de alta nuance)16 | Shadowing \+ 3–4 meses opcionais de BoldVoice (\~R\$ 69,56/mês) ou Speechling (\~R\$ 55,65/mês)22 | ChatGPT Plus (R\$ 99,90) ou Langua Unlimited (\~R\$ 92,75/mês)19 | **4h/mês prof. CELTA/DELTA no italki** (\~R\$ 560\) \+ Toastmasters (\~R\$ 66,78/mês)\*21 |

\*Toastmasters inclui taxa única inicial de US\$ 25 (\~R\$ 139\) para novos membros, além de eventuais taxas locais do clube21.

#### K1 · Protocolo Diário Executável (Base de 60 Minutos/Dia)

Quem busca acelerar a passagem de B2 para C1 em 6 a 12 meses deve mirar de 15 a 20 horas semanais, somando escuta autêntica em deslocamentos e tarefas domésticas à hora diária de prática deliberada70:

> 1. **Minutos 0–15 (Input e Mineração — 25%):** Assista a um trecho autêntico (entrevista, podcast em vídeo ou série) no asbplayer com legendas apenas em inglês; capture 5 a 8 frases que você quase compreendeu sem tradução (*almost understood*) e revise sua fila do **Anki FSRS-6** falando em voz alta16.  
> 2. **Minutos 15–30 (Fonética e Prosódia — 25%):** Execute **10 minutos de shadowing prosódico** com um trecho de 60 a 90 segundos já compreendido (máximo de 5–8 repetições, gravando a última tentativa para comparar ritmo e redução vocálica)9 e **5 minutos de treino direcionado** no ELSA, BoldVoice ou OpenPronounce sobre vogais tensa/frouxa, epêntese e acento lexical15.  
> 3. **Minutos 30–45 (Desenvolvimento de Fluência — 25%):** Conduza uma rodada do protocolo **4/3/2** (ou 3/2/1 em dias curtos) explicando um assunto do seu domínio profissional com vocabulário 100% conhecido1. Entre a primeira e a segunda entrega, peça à IA (ou revise sua gravação) para apontar apenas 2 ou 3 travas lexicais ou blocos mais naturais8.  
> 4. **Minutos 45–60 (Produção Comunicativa e Fricção — 25%):** Em três dias úteis, conduza um role-play adversarial de 15 minutos na IA (negociação, discordância educada, sabatina técnica) usando o prompt anti-bajulação abaixo; nos outros dois dias e no fim de semana, substitua a IA por **chamadas no Episoden**, sua **reunião no Toastmasters** e/ou sua **sessão semanal com tutor certificado no italki**17.

#### K1 · Engenharia de Prompt Anti-Bajulação para ChatGPT Voice e Gemini Live

Para bloquear elogios vazios, *recasts* passivos e chutes de pronúncia em IAs generalistas, configure suas instruções de voz seguindo as recomendações oficiais de prompting em tempo real (regras curtas em tópicos, diretrizes enfáticas em maiúsculas e exemplos concretos)189 combinadas aos *prompts* de autorreparo de Lyster e Saito5:

* **Imponha fricção realista:** *"ACT AS A SKEPTICAL SENIOR DIRECTOR (OR BUSY CLIENT). DO NOT BE OVERLY POLITE OR AGREEABLE. PUSH BACK ON WEAK ARGUMENTS, ASK SHARP FOLLOW-UP QUESTIONS WHEN MY POINT IS VAGUE, AND KEEP REPLIES UNDER 3 SENTENCES."*6  
* **Exija prompts de autorreparo em vez de recasts:** *"NEVER SILENTLY FIX MY GRAMMAR OR PRAISE MY ENGLISH. IF I MAKE A RECURRING ERROR (MISSING 'IT', NULL OBJECT, WRONG PREPOSITION, LITERAL PORTUGUESE TRANSLATION), STOP AND PROMPT ME TO SELF-REPAIR WITH A SHORT CLUE — FOR EXAMPLE: 'Did you drop the subject there? Try that clause again.' DO NOT GIVE ME THE ANSWER UNLESS MY SECOND ATTEMPT FAILS."*5  
* **Proíba diagnóstico acústico improvisado e padronize a auditoria final:** *"DO NOT GUESS OR SCORE MY PHONEME PRONUNCIATION. ONLY FLAG WHEN A WORD WAS GENUINELY UNINTELLIGIBLE. WHEN I SAY 'END SESSION', GIVE ME: (1) MY TOP 3 GRAMMAR/SYNTACTIC PATTERNS TO FIX, (2) 3 MORE IDIOMATIC COLLOCATIONS I MISSED, AND (3) 1 PRAGMATIC NOTE ON TONE AND DIRECTNESS."*24

#### K1 · Guia de Transição por Nível: Quando Mudar a Mistura de Ferramentas

Manter exatamente a mesma rotina do iniciante ao avançado desperdiça o potencial de cada etapa. Do nível **A1–A2 para o B1**, a prioridade é segurança psicológica, estrutura guiada e construção precoce do mapa fonético antes que vícios se fossilizem; ferramentas como **Speak**, **FreeLingo**, **ELSA Speak** e shadowing com legenda entregam o maior retorno nessa fase, enquanto ambientes abertos como Episoden ou Toastmasters ainda tendem a gerar sobrecarga cognitiva10.  
Na travessia de **B1 para B2**, o foco muda para automatização e rompimento da tradução mental. É o momento de migrar de trilhas roteirizadas para conversação aberta (**Langua**, **ChatGPT Voice** ou **Gemini Live**), instaurar o protocolo **4/3/2** diário e a mineração com **asbplayer \+ Anki FSRS-6**, e entrar no **Episoden** assim que você conseguir sustentar 5 minutos contínuos sobre temas cotidianos8.  
Por fim, na quebra de platô de **B2 para C1–C2**, os exercícios isolados de aplicativo atingem retorno decrescente27. O eixo da rotina deve deslocar-se para **imersão temática densa** (documentários, livros técnicos e debates sem legenda), **Toastmasters International** (oratória, improviso e manejo de audiência), **1 hora semanal com professor certificado CELTA/DELTA** focado em microerros de sintaxe-pragmática e **autoauditoria objetiva de gravações** — acompanhando a queda real de pausas no meio de orações, de pedidos de repetição por ouvintes nativos e da necessidade de simplificar o que você realmente queria expressar21. É nessa etapa final — quando a IA deixa de ser muleta e passa a servir apenas de aquecimento para interações humanas exigentes — que o inglês deixa de ser uma matéria estudada e se consolida como instrumento fluente de pensamento28.

##### K1 · Referências citadas

> 1. The Four Strands of Language Learning \- Biblingo, [https\://biblingo.com/the-four-strands-of-language-learning](https://biblingo.com/the-four-strands-of-language-learning)  
> 2. Balancing the Four Strands in Language Learning \| PDF \- Scribd, [https\://www\.scribd.com/document/917979335/The-Four-Strands](https://www.scribd.com/document/917979335/The-Four-Strands)  
> 3. Nation's Vocabulary Learning Insights \| PDF \- Scribd, [https\://www\.scribd.com/document/522266240/025-Learning-Vocabulary-in-Another-Language-by-I-S-P-Nation](https://www.scribd.com/document/522266240/025-Learning-Vocabulary-in-Another-Language-by-I-S-P-Nation)  
> 4. (PDF) Computer-assisted pronunciation training: A systematic review, [https\://www\.researchgate.net/publication/384149490\_Computer-assisted\_pronunciation\_training\_A\_systematic\_review](https://www.researchgate.net/publication/384149490_Computer-assisted_pronunciation_training_A_systematic_review)  
> 5. ORAL FEEDBACK IN CLASSROOM SLA \| Studies in Second, [https\://www\.cambridge.org/core/journals/studies-in-second-language-acquisition/article/oral-feedback-in-classroom-sla/4999EE1C8379B2BF026B148EAF373CA1](https://www.cambridge.org/core/journals/studies-in-second-language-acquisition/article/oral-feedback-in-classroom-sla/4999EE1C8379B2BF026B148EAF373CA1)  
> 6. Sycophancy is an Educational Safety Risk: Why LLM Tutors Need, [https\://arxiv.org/html/2605.14604v1](https://arxiv.org/html/2605.14604v1)  
> 7. the impact of AI chatbots versus human facilitation on EFL speaking, [https\://pmc.ncbi.nlm.nih.gov/articles/PMC12832806/](https://pmc.ncbi.nlm.nih.gov/articles/PMC12832806/)  
> 8. (PDF) Revised 4/3/2 Task: Fluency Training with Formulaic, [https\://www\.researchgate.net/publication/357937213\_Revised\_432\_Task\_Fluency\_Training\_with\_Formulaic\_Language\_in\_the\_EFL\_Classroom](https://www.researchgate.net/publication/357937213_Revised_432_Task_Fluency_Training_with_Formulaic_Language_in_the_EFL_Classroom)  
> 9. SHADOWING FOR LANGUAGE TEACHING, [http\://contact.teslontario.org/wp-content/uploads/2018/08/Hamada-Shadowing.pdf](http://contact.teslontario.org/wp-content/uploads/2018/08/Hamada-Shadowing.pdf)  
> 10. Shadowing for Language Learning: 2025 Review of 44 Studies, [https\://my-senpai.com/insights/shadowing-language-learning.html](https://my-senpai.com/insights/shadowing-language-learning.html)  
> 11. [https\://expertium.github.io/Benchmark.html](https://expertium.github.io/Benchmark.html)  
> 12. local-ai-english-tutor \- mauroturner \- GitHub, [https\://github.com/mauroturner/local-ai-english-tutor](https://github.com/mauroturner/local-ai-english-tutor)  
> 13. GitHub \- artcc/freelingo: Open-source, self-hosted AI language, [https\://github.com/ArtCC/freelingo](https://github.com/ArtCC/freelingo)  
> 14. The best open source frameworks for building realtime voice and, [https\://livekit.com/blog/best-open-source-voice-and-video-ai-agent-frameworks](https://livekit.com/blog/best-open-source-voice-and-video-ai-agent-frameworks)  
> 15. GitHub \- OpenPronounce/OpenPronounce: Open-source, self, [https\://github.com/Halleck45/OpenPronounce](https://github.com/Halleck45/OpenPronounce)  
> 16. Asbplayer \- GitHub, [https\://github.com/asbplayer/asbplayer](https://github.com/asbplayer/asbplayer)  
> 17. Cambly ou italki ou Fluencypass? Preços e qual é melhor \[2027\], [https\://aprenderedemais.com.br/cambly-ou-italki/](https://aprenderedemais.com.br/cambly-ou-italki/)  
> 18. 6 Best AI Language Learning App in 2026: 6 Top Picks Tested and, [https\://www\.upskillist.com/blog/best-ai-language-learning-app-2026/](https://www.upskillist.com/blog/best-ai-language-learning-app-2026/)  
> 19. Quanto custa um app de inglês com IA em 2026 \- Cláudia, [https\://webclaudia.com/blog/quanto-custa-app-de-ingles-com-ia/](https://webclaudia.com/blog/quanto-custa-app-de-ingles-com-ia/)  
> 20. Episoden App Alternative: Free English Practice \- SpeakDuo, [https\://www\.speakduo.com/episoden-alternative](https://www.speakduo.com/episoden-alternative)  
> 21. Toastmasters International \-Home, [https\://www\.toastmasters.org/](https://www.toastmasters.org/)  
> 22. [unknown\_url](http://docs.google.com/unknown_url)  
> 23. When Speech Recognition Gets Too Helpful for Language Learning, [https\://www\.speak.com/blog/when-speech-recognition-gets-too-helpful-for-language-learning](https://www.speak.com/blog/when-speech-recognition-gets-too-helpful-for-language-learning)  
> 24. Prior over Evidence: Stereotype-Driven Diagnosis in LLM-Based L2, [https\://arxiv.org/html/2606.15325](https://arxiv.org/html/2606.15325)  
> 25. (PDF) Sycophantic AI Decreases Prosocial Intentions and Promotes, [https\://www\.researchgate.net/publication/396142750\_Sycophantic\_AI\_Decreases\_Prosocial\_Intentions\_and\_Promotes\_Dependence](https://www.researchgate.net/publication/396142750_Sycophantic_AI_Decreases_Prosocial_Intentions_and_Promotes_Dependence)  
> 26. How Conversational AI is Redefining Oral Proficiency and Autonomy, [https\://ijcrt.org/fulltext.php?paper=IJCRT2611518](https://ijcrt.org/fulltext.php?paper=IJCRT2611518)  
> 27. Speak vs ELSA Speak: 2026 Comparison for English Fluency Practice, [https\://engvarta.com/speak-vs-elsa-speak-english-fluency-comparison/](https://engvarta.com/speak-vs-elsa-speak-english-fluency-comparison/)  
> 28. AI English Tutor vs Human Tutor: Which Is Better for Speaking (2026), [https\://www\.talkdrill.com/blog/ai-tutor-vs-human-tutor/](https://www.talkdrill.com/blog/ai-tutor-vs-human-tutor/)  
> 29. AI vs. Human Tutor for Language Speaking Practice (2026) \- ISSEN, [https\://www\.issen.com/blog/ai-vs-human-tutor-language-speaking/](https://www.issen.com/blog/ai-vs-human-tutor-language-speaking/)  
> 30. EXAMINING THE EFFECTS OF EXPLICIT PRONUNCIATION, [https\://www\.cambridge.org/core/journals/studies-in-second-language-acquisition/article/examining-the-effects-of-explicit-pronunciation-instruction-on-the-development-of-l2-pronunciation/F422D0142C594045E1228CC03A6F3804](https://www.cambridge.org/core/journals/studies-in-second-language-acquisition/article/examining-the-effects-of-explicit-pronunciation-instruction-on-the-development-of-l2-pronunciation/F422D0142C594045E1228CC03A6F3804)  
> 31. TBLT implementation and evaluation: A meta-analysis \| Request PDF, [https\://www\.researchgate.net/publication/322034328\_TBLT\_implementation\_and\_evaluation\_A\_meta-analysis](https://www.researchgate.net/publication/322034328_TBLT_implementation_and_evaluation_A_meta-analysis)  
> 32. Technology-Mediated Task-Based Language Teaching: A Meta, [https\://utppublishing.com/doi/10.3138/calico-2024-0029](https://utppublishing.com/doi/10.3138/calico-2024-0029)  
> 33. How effective is task-based language teaching to enhance second, [https\://www\.researchgate.net/publication/365021726\_How\_effective\_is\_task-based\_language\_teaching\_to\_enhance\_second\_language\_learning\_A\_technical\_comment\_on\_Bryfonski\_and\_McKay\_2019](https://www.researchgate.net/publication/365021726_How_effective_is_task-based_language_teaching_to_enhance_second_language_learning_A_technical_comment_on_Bryfonski_and_McKay_2019)  
> 34. Improving Speaking Fluency Through 4/3/2 Technique and Self, [https\://www\.researchgate.net/publication/362697362\_Improving\_Speaking\_Fluency\_Through\_432\_Technique\_and\_Self-Assessment](https://www.researchgate.net/publication/362697362_Improving_Speaking_Fluency_Through_432_Technique_and_Self-Assessment)  
> 35. Modified 4-3-2 Technique: Evaluating the Speaking Performance of, [http\://ijmrap.com/wp-content/uploads/2025/07/IJMRAP-V8N1P92Y25.pdf](http://ijmrap.com/wp-content/uploads/2025/07/IJMRAP-V8N1P92Y25.pdf)  
> 36. An Exploratory Study into Trade-off Effects of Complexity, Accuracy, [https\://www\.researchgate.net/publication/301916864\_An\_Exploratory\_Study\_into\_Trade-off\_Effects\_of\_Complexity\_Accuracy\_and\_Fluency\_on\_Young\_Learners'\_Oral\_Task\_Repetition](https://www.researchgate.net/publication/301916864_An_Exploratory_Study_into_Trade-off_Effects_of_Complexity_Accuracy_and_Fluency_on_Young_Learners'_Oral_Task_Repetition)  
> 37. The Effects of Task Repetition Schedules on L2 Fluency Enhancement, [https\://www\.mdpi.com/2226-471X/8/4/252](https://www.mdpi.com/2226-471X/8/4/252)  
> 38. Fossilization and Plateau Effect in Second Language Acquisition, [https\://www\.researchgate.net/publication/326067029\_Fossilization\_and\_Plateau\_Effect\_in\_Second\_Language\_Acquisition](https://www.researchgate.net/publication/326067029_Fossilization_and_Plateau_Effect_in_Second_Language_Acquisition)  
> 39. Understanding Fossilization in SLA \| PDF \| Second Language \- Scribd, [https\://www\.scribd.com/document/603346664/Fossilization](https://www.scribd.com/document/603346664/Fossilization)  
> 40. Oral Corrective Feedback in SLA Meta-Analysis \| PDF \- Scribd, [https\://www\.scribd.com/document/878074641/Lyster-ORALFEEDBACKCLASSROOM-2010](https://www.scribd.com/document/878074641/Lyster-ORALFEEDBACKCLASSROOM-2010)  
> 41. learning-wiki/claims/corrective-feedback-effect-on-l2-development-is, [https\://github.com/Learning-Design-Alliance/learning-wiki/blob/main/claims/corrective-feedback-effect-on-l2-development-is-significant-and-durable.md](https://github.com/Learning-Design-Alliance/learning-wiki/blob/main/claims/corrective-feedback-effect-on-l2-development-is-significant-and-durable.md)  
> 42. (PDF) Meta-analysis in Second Language Research \- ResearchGate, [https\://www\.researchgate.net/publication/231774631\_Meta-analysis\_in\_Second\_Language\_Research\_Choices\_and\_Challenges](https://www.researchgate.net/publication/231774631_Meta-analysis_in_Second_Language_Research_Choices_and_Challenges)  
> 43. Oral corrective feedback in second language classrooms, [https\://www\.cambridge.org/core/journals/language-teaching/article/oral-corrective-feedback-in-second-language-classrooms/B33FC71C12A1317DCA0CE704B7B0BC00](https://www.cambridge.org/core/journals/language-teaching/article/oral-corrective-feedback-in-second-language-classrooms/B33FC71C12A1317DCA0CE704B7B0BC00)  
> 44. Contexts of Corrective Feedback and Their Effects (Part VI), [https\://www\.cambridge.org/core/product/identifier/9781108589789%23PTN-BP-6/type/BOOK\_PART](https://www.cambridge.org/core/product/identifier/9781108589789%23PTN-BP-6/type/BOOK_PART)  
> 45. Instructed Second Language Acquisition literature review, [https\://www-leland.stanford.edu/\~hakuta/Courses/Ed388%20Website/Resources/Instructional%20Resources/Ellis%20Instructed-second-language%20-%20latest%20version.pdf](https://www-leland.stanford.edu/~hakuta/Courses/Ed388%20Website/Resources/Instructional%20Resources/Ellis%20Instructed-second-language%20-%20latest%20version.pdf)  
> 46. Oral Feedback in Classroom SLA: A Meta-Analysis \- ResearchGate, [https\://www\.researchgate.net/publication/234580927\_Oral\_Feedback\_in\_Classroom\_SLA\_A\_Meta-Analysis](https://www.researchgate.net/publication/234580927_Oral_Feedback_in_Classroom_SLA_A_Meta-Analysis)  
> 47. (PDF) Effects of Second Language Pronunciation Teaching Revisited, [https\://www\.researchgate.net/publication/331271213\_Effects\_of\_Second\_Language\_Pronunciation\_Teaching\_Revisited\_A\_Proposed\_Measurement\_Framework\_and\_Meta-Analysis](https://www.researchgate.net/publication/331271213_Effects_of_Second_Language_Pronunciation_Teaching_Revisited_A_Proposed_Measurement_Framework_and_Meta-Analysis)  
> 48. The Effectiveness of Second Language Pronunciation Instruction, [https\://www\.researchgate.net/publication/274178849\_The\_Effectiveness\_of\_Second\_Language\_Pronunciation\_Instruction\_A\_Meta-Analysis](https://www.researchgate.net/publication/274178849_The_Effectiveness_of_Second_Language_Pronunciation_Instruction_A_Meta-Analysis)  
> 49. (PDF) ENGLISH PRONUNCIATION IN COMMUNICATION, [https\://www\.researchgate.net/publication/416755119\_ENGLISH\_PRONUNCIATION\_IN\_COMMUNICATION](https://www.researchgate.net/publication/416755119_ENGLISH_PRONUNCIATION_IN_COMMUNICATION)  
> 50. Assessment of L2 Speech Global Dimensions using Large Audio, [https\://pdfs.semanticscholar.org/afcf/298357ae11bd3c8272ab13f4e28ab50473e2.pdf](https://pdfs.semanticscholar.org/afcf/298357ae11bd3c8272ab13f4e28ab50473e2.pdf)  
> 51. Teaching segmentals vs. suprasegmentals: Different effects of, [https\://iastatedigitalpress.com/psllt/article/15369/galley/13556/view/](https://iastatedigitalpress.com/psllt/article/15369/galley/13556/view/)  
> 52. (PDF) Exploring linguistic features in young foreign language, [https\://www\.researchgate.net/publication/416593596\_Exploring\_linguistic\_features\_in\_young\_foreign\_language\_learners'\_speech\_The\_interplay\_of\_learner\_background\_educational\_context\_and\_time\_in\_6\_months\_of\_development](https://www.researchgate.net/publication/416593596_Exploring_linguistic_features_in_young_foreign_language_learners'_speech_The_interplay_of_learner_background_educational_context_and_time_in_6_months_of_development)  
> 53. High variability phonetic training (HVPT): A meta-analysis of L2, [https\://www\.cambridge.org/core/journals/studies-in-second-language-acquisition/article/high-variability-phonetic-training-hvpt-a-metaanalysis-of-l2-perceptual-training-studies/6ABB8C1F32D88D53EA8D05A4565E76F6](https://www.cambridge.org/core/journals/studies-in-second-language-acquisition/article/high-variability-phonetic-training-hvpt-a-metaanalysis-of-l2-perceptual-training-studies/6ABB8C1F32D88D53EA8D05A4565E76F6)  
> 54. Shadowing for Fluency, Prosody, and Listening Comprehension, [https\://gianfrancoconti.com/2025/07/26/shadowing-for-fluency-prosody-and-listening-comprehension-the-what-why-and-how-according-to-sla-research/](https://gianfrancoconti.com/2025/07/26/shadowing-for-fluency-prosody-and-listening-comprehension-the-what-why-and-how-according-to-sla-research/)  
> 55. Shadowing as a Practice in Second Language Acquisition, [https\://www\.researchgate.net/publication/333202285\_Shadowing\_as\_a\_Practice\_in\_Second\_Language\_Acquisition\_Connecting\_Inputs\_and\_Outputs](https://www.researchgate.net/publication/333202285_Shadowing_as_a_Practice_in_Second_Language_Acquisition_Connecting_Inputs_and_Outputs)  
> 56. A Systematic Review of Research on the use of Shadowing for, [https\://www\.researchgate.net/publication/395163218\_A\_Systematic\_Review\_of\_Research\_on\_the\_use\_of\_Shadowing\_for\_Second\_Language\_Pronunciation\_Teaching](https://www.researchgate.net/publication/395163218_A_Systematic_Review_of_Research_on_the_use_of_Shadowing_for_Second_Language_Pronunciation_Teaching)  
> 57. The role of multiword sequences in fluent speech, [https\://www\.cambridge.org/core/journals/studies-in-second-language-acquisition/article/role-of-multiword-sequences-in-fluent-speech/FAB18835B2117A299C33F8F502248C81](https://www.cambridge.org/core/journals/studies-in-second-language-acquisition/article/role-of-multiword-sequences-in-fluent-speech/FAB18835B2117A299C33F8F502248C81)  
> 58. The role of formulaic sequences in L2 speaking \- ResearchGate, [https\://www\.researchgate.net/publication/357182719\_The\_role\_of\_formulaic\_sequences\_in\_L2\_speaking](https://www.researchgate.net/publication/357182719_The_role_of_formulaic_sequences_in_L2_speaking)  
> 59. Best Spaced Repetition Apps 2026: FSRS vs SM-2 Ranked, [https\://studyglen.com/guides/best-spaced-repetition-apps](https://studyglen.com/guides/best-spaced-repetition-apps)  
> 60. Spaced Repetition Algorithms: FSRS vs SM-2 vs SM-18 \- RemNote, [https\://www\.remnote.com/blog/spaced-repetition-algorithms](https://www.remnote.com/blog/spaced-repetition-algorithms)  
> 61. R bindings for fsrs-rs spaced repetition algorithm \- GitHub, [https\://github.com/open-spaced-repetition/r-fsrs](https://github.com/open-spaced-repetition/r-fsrs)  
> 62. What are the main differences between SM-2 and FSRS? : r/Anki, [https\://www\.reddit.com/r/Anki/comments/10ajq3t/what\_are\_the\_main\_differences\_between\_sm2\_and\_fsrs/](https://www.reddit.com/r/Anki/comments/10ajq3t/what_are_the_main_differences_between_sm2_and_fsrs/)  
> 63. Anki Sentence Mining from Video \- Miteiru, [https\://miteiru.hocky.id/sentence-mining](https://miteiru.hocky.id/sentence-mining)  
> 64. Chapter 5 THE CEFR ILLUSTRATIVE DESCRIPTOR SCALES, [https\://rm.coe.int/chapter-5-communicative-language-competences/1680a084c3](https://rm.coe.int/chapter-5-communicative-language-competences/1680a084c3)  
> 65. CEFR B2 vs C1: Key Differences Explained \- CEFRHub, [https\://cefrhub.ai/en/blog/cefr-b2-vs-c1-differences/](https://cefrhub.ai/en/blog/cefr-b2-vs-c1-differences/)  
> 66. CEFR 2020: Speaking Interaction Descriptors \| PDF \- Scribd, [https\://www\.scribd.com/document/872990001/CEFR-Companion-Volume-eng-49](https://www.scribd.com/document/872990001/CEFR-Companion-Volume-eng-49)  
> 67. (PDF) A Meta-analysis of the Effectiveness of Second Language, [https\://www\.researchgate.net/publication/364367784\_A\_Meta-analysis\_of\_the\_Effectiveness\_of\_Second\_Language\_Pragmatics\_Instruction](https://www.researchgate.net/publication/364367784_A_Meta-analysis_of_the_Effectiveness_of_Second_Language_Pragmatics_Instruction)  
> 68. Meta-Analysis of L2 Request Instruction \| PDF \| Effect Size \- Scribd, [https\://www\.scribd.com/document/954455189/A-Meta-Analytic-Study-of-Instructed-Second-Language-Pragmatics-a-Case-of-the-Speech-Act-of-Request](https://www.scribd.com/document/954455189/A-Meta-Analytic-Study-of-Instructed-Second-Language-Pragmatics-a-Case-of-the-Speech-Act-of-Request)  
> 69. KOREAN JOURNAL OF ENGLISH LANGUAGE AND LINGUISTICS, [http\://journal.kasell.or.kr/xml/49755/49755.pdf](http://journal.kasell.or.kr/xml/49755/49755.pdf)  
> 70. Strategies and Challenges in Moving from B2 to C1/C2 Levels, [https\://distantreader.org/stacks/journals-ojs/stem/stem-8306.htm](https://distantreader.org/stacks/journals-ojs/stem/stem-8306.htm)  
> 71. A Comparison of Reading Development by Learners of Japanese in, [https\://scholarsarchive.byu.edu/cgi/viewcontent.cgi?article=8831\&context=facpub](https://scholarsarchive.byu.edu/cgi/viewcontent.cgi?article=8831&context=facpub)  
> 72. Estudios de lingüística inglesa aplicada \- idUS, [https\://idus.us.es/bitstreams/ff8504e2-e848-4ff1-b107-6c95b2e280b4/download](https://idus.us.es/bitstreams/ff8504e2-e848-4ff1-b107-6c95b2e280b4/download)  
> 73. THE ROLE OF LEARNING ENVIRONMENT IN THE, [https\://www\.cambridge.org/core/journals/studies-in-second-language-acquisition/article/role-of-learning-environment-in-the-development-of-pragmatic-comprehension/46D374BA07F69B14B78374205AB2233E](https://www.cambridge.org/core/journals/studies-in-second-language-acquisition/article/role-of-learning-environment-in-the-development-of-pragmatic-comprehension/46D374BA07F69B14B78374205AB2233E)  
> 74. Middlebury Summer Programs I-20 Application Instructions, [https\://www\.middlebury.edu/international-student-and-scholar-services/forms-and-resources/new-and-returning-student-forms-2](https://www.middlebury.edu/international-student-and-scholar-services/forms-and-resources/new-and-returning-student-forms-2)  
> 75. Middlebury's 8 week language immersion is \$30,000. My 7 ... \- Reddit, [https\://www\.reddit.com/r/languagelearning/comments/1dj130b/middleburys\_8\_week\_language\_immersion\_is\_30000\_my/](https://www.reddit.com/r/languagelearning/comments/1dj130b/middleburys_8_week_language_immersion_is_30000_my/)  
> 76. Foreign language learning in study-abroad and at-home contexts, [https\://www\.lotpublications.nl/Documents/601\_fulltext.pdf](https://www.lotpublications.nl/Documents/601_fulltext.pdf)  
> 77. (PDF) L1 Brazilian Portuguese Phonetic Interference on L2 English, [https\://www\.researchgate.net/publication/343986173\_L1\_Brazilian\_Portuguese\_Phonetic\_Interference\_on\_L2\_English\_An\_Analysis\_Based\_on\_Corpora](https://www.researchgate.net/publication/343986173_L1_Brazilian_Portuguese_Phonetic_Interference_on_L2_English_An_Analysis_Based_on_Corpora)  
> 78. the production of english high-front vowels by brazilian learners, [https\://www\.researchgate.net/publication/311044978\_THE\_PRODUCTION\_OF\_ENGLISH\_HIGH-FRONT\_VOWELS\_BY\_BRAZILIAN\_LEARNERS](https://www.researchgate.net/publication/311044978_THE_PRODUCTION_OF_ENGLISH_HIGH-FRONT_VOWELS_BY_BRAZILIAN_LEARNERS)  
> 79. Pronunciation instruction and syllabic-pattern discrimination, [https\://www\.iastatedigitalpress.com/psllt/article/15211/galley/13708/view/](https://www.iastatedigitalpress.com/psllt/article/15211/galley/13708/view/)  
> 80. (PDF) Word-final stops in Brazilian Portuguese English: acquisition, [https\://www\.researchgate.net/publication/49618053\_Word-final\_stops\_in\_Brazilian\_Portuguese\_English\_acquisition\_and\_pronunciation\_instruction](https://www.researchgate.net/publication/49618053_Word-final_stops_in_Brazilian_Portuguese_English_acquisition_and_pronunciation_instruction)  
> 81. Brazilian efl learners production of vowel epenthesis in words, [https\://repositorio.ufsc.br/handle/123456789/88753](https://repositorio.ufsc.br/handle/123456789/88753)  
> 82. The case of i-epenthesis by Brazilian Portuguese learners of English, [https\://www\.scielo.br/j/ides/a/84qPK4M6Cx7fjJvwFsyBsNm/?lang=en](https://www.scielo.br/j/ides/a/84qPK4M6Cx7fjJvwFsyBsNm/?lang=en)  
> 83. The case of i-epenthesis by Brazilian Portuguese learners of English, [https\://www\.ndl.gov.in/re\_document/scielo/scielo/10\_5007\_2175\_8026\_2017v70n3p169](https://www.ndl.gov.in/re_document/scielo/scielo/10_5007_2175_8026_2017v70n3p169)  
> 84. PALATALIZATION IN BRAZILIAN PORTUGUESE/ENGLISH, [http\://www\.revel.inf.br/files/fe59a6e59b94fe09ec627891b292225a.pdf](http://www.revel.inf.br/files/fe59a6e59b94fe09ec627891b292225a.pdf)  
> 85. Brazilian Portuguese Phonology: A Complete Guide to Sounds and, [https\://www\.remitly.com/blog/education/brazilian-portuguese-phonology-guide/](https://www.remitly.com/blog/education/brazilian-portuguese-phonology-guide/)  
> 86. second language perception of english vowels by portuguese, [https\://www\.scielo.br/j/ides/a/V4FGY6dRnHkYPtLz6jHMH5p/?lang=en](https://www.scielo.br/j/ides/a/V4FGY6dRnHkYPtLz6jHMH5p/?lang=en)  
> 87. The interrelation between the perception and production of English, [https\://www\.researchgate.net/publication/221489866\_The\_interrelation\_between\_the\_perception\_and\_production\_of\_English\_vowels\_by\_native\_speakers\_of\_Brazilian\_Portuguese](https://www.researchgate.net/publication/221489866_The_interrelation_between_the_perception_and_production_of_English_vowels_by_native_speakers_of_Brazilian_Portuguese)  
> 88. Examining vowel intelligibility in Brazilian Portuguese EFL learners, [https\://www\.researchgate.net/publication/387917336\_EXAMINING\_VOWEL\_INTELLIGIBILITY\_IN\_BRAZILIAN\_PORTUGUESE\_EFL\_LEARNERS\_A\_STUDY\_USING\_AUTOMATIC\_SPEECH\_RECOGNITION](https://www.researchgate.net/publication/387917336_EXAMINING_VOWEL_INTELLIGIBILITY_IN_BRAZILIAN_PORTUGUESE_EFL_LEARNERS_A_STUDY_USING_AUTOMATIC_SPEECH_RECOGNITION)  
> 89. Intonational interference in English-L2 Brazilian speakers, [https\://www\.isca-archive.org/speechprosody\_2022/buzan22\_speechprosody.html](https://www.isca-archive.org/speechprosody_2022/buzan22_speechprosody.html)  
> 90. Effect of L2 Experience on Prosody and Fluency Characteristics of, [https\://www\.researchgate.net/publication/229078332\_LEARNING\_SECOND\_LANGUAGE\_SUPRASEGMENTALS\_Effect\_of\_L2\_Experience\_on\_Prosody\_and\_Fluency\_Characteristics\_of\_L2\_Speech](https://www.researchgate.net/publication/229078332_LEARNING_SECOND_LANGUAGE_SUPRASEGMENTALS_Effect_of_L2_Experience_on_Prosody_and_Fluency_Characteristics_of_L2_Speech)  
> 91. Syntax-Pragmatics Interface: Brazilian-Portuguese L2 Acquisition of, [https\://www\.lingref.com/cpp/hls/9/paper1381.pdf](https://www.lingref.com/cpp/hls/9/paper1381.pdf)  
> 92. The Influence of Portuguese Syntax on the Learning of English as a, [https\://www\.researchgate.net/publication/354656101\_The\_Influence\_of\_Portuguese\_Syntax\_on\_the\_Learning\_of\_English\_as\_a\_Foreign\_Language\_The\_Case\_of\_Null\_Subject](https://www.researchgate.net/publication/354656101_The_Influence_of_Portuguese_Syntax_on_the_Learning_of_English_as_a_Foreign_Language_The_Case_of_Null_Subject)  
> 93. acomodação sintática na aquisição de passivas em inglês, [https\://remunom.ojsbr.com/multidisciplinar/article/download/5990/5681/23751](https://remunom.ojsbr.com/multidisciplinar/article/download/5990/5681/23751)  
> 94. universidade federal da paraíba, [https\://repositorio.ufpb.br/jspui/bitstream/123456789/27060/1/MatheusDeAlmeidaBarbosa\_Tese.pdf](https://repositorio.ufpb.br/jspui/bitstream/123456789/27060/1/MatheusDeAlmeidaBarbosa_Tese.pdf)  
> 95. Estratégias de hedging: um estudo comparativo entre o português, [https\://ojs.uel.br/revistas/uel/index.php/entretextos/article/download/30346/25589/177951](https://ojs.uel.br/revistas/uel/index.php/entretextos/article/download/30346/25589/177951)  
> 96. I can interpret common pragmatic meanings (polite refusals, indirect, [https\://www\.varsitytutors.com/learner/subjects/portuguese/lessons/interpreting-pragmatic-meanings](https://www.varsitytutors.com/learner/subjects/portuguese/lessons/interpreting-pragmatic-meanings)  
> 97. Pragmatic and Sociocultural Aspects of 'Brazilian English' and, [https\://www\.ijscl.com/article\_11538\_6d869701a685e45195a77f7803b693b5.pdf](https://www.ijscl.com/article_11538_6d869701a685e45195a77f7803b693b5.pdf)  
> 98. CEFR Levels Explained: Measurement vs Workplace Readiness, [https\://www\.talaera.com/corporate-training/cefr-levels-explained/](https://www.talaera.com/corporate-training/cefr-levels-explained/)  
> 99. A Quasi-Experimental Study of Chatbot-Mediated Oral Practice in, [https\://ojs.barkahpublishing.com/index.php/jeptt/article/download/122/106/244](https://ojs.barkahpublishing.com/index.php/jeptt/article/download/122/106/244)  
> 100. Reducing English speaking anxiety through voice-based AI chatbots, [https\://journal2.uad.ac.id/index.php/ijei/article/download/16021/6498/76128](https://journal2.uad.ac.id/index.php/ijei/article/download/16021/6498/76128)  
> 101. use of ai-powered chatbots in reducing speaking anxiety among, [https\://www\.researchgate.net/publication/417266902\_USE\_OF\_AI-POWERED\_CHATBOTS\_IN\_REDUCING\_SPEAKING\_ANXIETY\_AMONG\_ENGLISH\_LANGUAGE\_LEARNERS\_A\_PSYCHOLOGICAL\_PERSPECTIVE](https://www.researchgate.net/publication/417266902_USE_OF_AI-POWERED_CHATBOTS_IN_REDUCING_SPEAKING_ANXIETY_AMONG_ENGLISH_LANGUAGE_LEARNERS_A_PSYCHOLOGICAL_PERSPECTIVE)  
> 102. A meta-analysis examining AI-assisted L2 learning \- ResearchGate, [https\://www\.researchgate.net/publication/389942590\_A\_meta-analysis\_examining\_AI-assisted\_L2\_learning](https://www.researchgate.net/publication/389942590_A_meta-analysis_examining_AI-assisted_L2_learning)  
> 103. (PDF) AI tutoring outperforms in-class active learning \- ResearchGate, [https\://www\.researchgate.net/publication/392839220\_AI\_tutoring\_outperforms\_in-class\_active\_learning\_an\_RCT\_introducing\_a\_novel\_research-based\_design\_in\_an\_authentic\_educational\_setting](https://www.researchgate.net/publication/392839220_AI_tutoring_outperforms_in-class_active_learning_an_RCT_introducing_a_novel_research-based_design_in_an_authentic_educational_setting)  
> 104. AI Tutor vs Certified Teacher: What the Research Shows \- Genie, [https\://genieteacher.com/blogs/ai-tutor-vs-certified-teacher](https://genieteacher.com/blogs/ai-tutor-vs-certified-teacher)  
> 105. AI and human tutoring yield equivalent GRE learning gains \- arXiv, [https\://arxiv.org/html/2609.28470v1](https://arxiv.org/html/2609.28470v1)  
> 106. AI Tutors in 2026: What Research Proves and What Is Hype \- Softbook, [https\://softbook.app/blog/en/ai-in-education-research/](https://softbook.app/blog/en/ai-in-education-research/)  
> 107. Speak App Review 2026: Is It Worth It? Price, Pros and Cons \- Fluently, [https\://getfluently.app/blog/speak-app-review](https://getfluently.app/blog/speak-app-review)  
> 108. How Pronunciation Assessment Works (and How Accurate It Is), [https\://www\.taalhammer.com/how-pronunciation-assessment-works/](https://www.taalhammer.com/how-pronunciation-assessment-works/)  
> 109. Measuring Acoustic Perception in Large Audio Language Models, [https\://openreview.net/pdf/bbb7f07773d7eaaf19cb7a71341077f82ade183d.pdf](https://openreview.net/pdf/bbb7f07773d7eaaf19cb7a71341077f82ade183d.pdf)  
> 110. Prior over Evidence: Stereotype-Driven Diagnosis in LLM-Based L2, [https\://arxiv.org/html/2606.15325v1](https://arxiv.org/html/2606.15325v1)  
> 111. (PDF) Does AI transcribe every accent as General American, [https\://www\.researchgate.net/publication/417294855\_Does\_AI\_transcribe\_every\_accent\_as\_General\_American\_Variety\_normalization\_in\_phonetic\_transcription\_by\_multimodal\_models](https://www.researchgate.net/publication/417294855_Does_AI_transcribe_every_accent_as_General_American_Variety_normalization_in_phonetic_transcription_by_multimodal_models)  
> 112. AI-sycophancy and criticality in education \| BERA, [https\://www\.bera.ac.uk/blog/ai-sycophancy-and-criticality-in-education](https://www.bera.ac.uk/blog/ai-sycophancy-and-criticality-in-education)  
> 113. AI Sycophancy Is a Teaching Risk, Not a Feature, [https\://siai.org/memo/2025/10/202510281815](https://siai.org/memo/2025/10/202510281815)  
> 114. LiveKit Agents 2026: Build & Deploy Voice AI (with Costs) \- Fora Soft, [https\://www\.forasoft.com/blog/article/livekit-ai-agents-guide](https://www.forasoft.com/blog/article/livekit-ai-agents-guide)  
> 115. ai-tutor · GitHub Topics, [https\://github.com/topics/ai-tutor](https://github.com/topics/ai-tutor)  
> 116. OpenLingo \- pretzelai \- GitHub, [https\://github.com/pretzelai/openlingo](https://github.com/pretzelai/openlingo)  
> 117. GitHub \- speaktosi/ai-english-tutor: Free, open-source AI English, [https\://github.com/speaktosi/ai-english-tutor](https://github.com/speaktosi/ai-english-tutor)  
> 118. GitHub \- hujiulin/EchoWise: Just talk. An open-source desktop AI, [https\://github.com/hujiulin/EchoWise](https://github.com/hujiulin/EchoWise)  
> 119. GitHub \- affromero/Sotto: Self-hosted, open source AI language, [https\://github.com/affromero/Sotto](https://github.com/affromero/Sotto)  
> 120. GitHub \- MontrealCorpusTools/Montreal-Forced-Aligner, [https\://github.com/MontrealCorpusTools/Montreal-Forced-Aligner](https://github.com/MontrealCorpusTools/Montreal-Forced-Aligner)  
> 121. WhisperX: Automatic Speech Recognition with Word-level ... \- GitHub, [https\://github.com/m-bain/whisperx](https://github.com/m-bain/whisperx)  
> 122. WhisperX 2026: Word Timestamps \+ Speaker Diarization Guide, [https\://localaimaster.com/blog/whisperx-guide](https://localaimaster.com/blog/whisperx-guide)  
> 123. Praat: Doing Phonetics By Computer \- GitHub, [https\://github.com/praat/praat.github.io](https://github.com/praat/praat.github.io)  
> 124. crazycloud/mispronunciation-detection-diagnosis-wav2vec2-and-llm, [https\://github.com/crazycloud/mispronunciation-detection-diagnosis-wav2vec2-and-llm](https://github.com/crazycloud/mispronunciation-detection-diagnosis-wav2vec2-and-llm)  
> 125. DrWangZezhao/virtual-speech-therapy \- GitHub, [https\://github.com/DrWangZezhao/virtual-speech-therapy](https://github.com/DrWangZezhao/virtual-speech-therapy)  
> 126. Fsrs4anki \- OpenAgentSkill, [https\://www\.openagentskill.com/skills/open-spaced-repetition-fsrs4anki](https://www.openagentskill.com/skills/open-spaced-repetition-fsrs4anki)  
> 127. Expertium \- GitHub, [https\://github.com/Expertium](https://github.com/Expertium)  
> 128. asbplayer \- jp-mining-note \- GitHub Pages, [https\://arbyste.github.io/jp-mining-note-prerelease/setupasbplayer/](https://arbyste.github.io/jp-mining-note-prerelease/setupasbplayer/)  
> 129. The EASIEST way to create Anki cards with ASB Player \- YouTube, [https\://www\.youtube.com/watch?v=jXO4gmCmcNE](https://www.youtube.com/watch?v=jXO4gmCmcNE)  
> 130. Compare All 16 Education Apps for Edge \- Which is the Best?, [https\://tooltivity.com/extensions/compare/category/education/edge](https://tooltivity.com/extensions/compare/category/education/edge)  
> 131. Open Source Speech-to-Speech Models (2026), Compared \- VDF.AI, [https\://vdf.ai/blog/open-source-speech-to-speech-models/](https://vdf.ai/blog/open-source-speech-to-speech-models/)  
> 132. GitHub \- kyutai-labs/moshi: Moshi is a speech-text foundation model, [https\://github.com/kyutai-labs/moshi](https://github.com/kyutai-labs/moshi)  
> 133. Qwen3-omni is a natively end-to-end, omni-modal LLM ... \- GitHub, [https\://github.com/QwenLM/Qwen3-Omni](https://github.com/QwenLM/Qwen3-Omni)  
> 134. Free AI Models: Licences, Hardware and the Catch (2026), [https\://valuestreamai.com/free-models](https://valuestreamai.com/free-models)  
> 135. LiveKit vs Pipecat for AI Voice Agents: Complete Guide \- rtc league, [https\://rtcleague.com/blogs/livekit-vs-pipecat-ai-voice-agents](https://rtcleague.com/blogs/livekit-vs-pipecat-ai-voice-agents)  
> 136. Pipecat AI, [https\://www\.pipecat.ai/](https://www.pipecat.ai/)  
> 137. Pipecat vs LiveKit Agents: Which Voice Framework to Build On, [https\://www\.dograh.com/feeds/blog/pipecat-livekit-agents](https://www.dograh.com/feeds/blog/pipecat-livekit-agents)  
> 138. pipecat-ai/pipecat: Open Source framework for voice agents, [https\://github.com/pipecat-ai/pipecat](https://github.com/pipecat-ai/pipecat)  
> 139. GitHub \- livekit/agents: A framework for building realtime voice AI, [https\://github.com/livekit/agents](https://github.com/livekit/agents)  
> 140. Add LiveKitWorkerRunner for livekit-agents compatibility · Issue \#3505, [https\://github.com/pipecat-ai/pipecat/issues/3505](https://github.com/pipecat-ai/pipecat/issues/3505)  
> 141. Analyze Pronunciation with Twilio, OpenAI, and Azure, [https\://www\.twilio.com/en-us/blog/ai-voice-analyze-pronunciation-twilio-programmable-voice-openai-azure-speech](https://www.twilio.com/en-us/blog/ai-voice-analyze-pronunciation-twilio-programmable-voice-openai-azure-speech)  
> 142. Top 10 Open Source AI Audio Models in 2026 \- DataCamp, [https\://www\.datacamp.com/blog/top-open-source-ai-audio-models](https://www.datacamp.com/blog/top-open-source-ai-audio-models)  
> 143. 10 Best Open Source TTS Models in 2026 (License-Checked), [https\://www\.cekura.ai/blogs/open-source-tts](https://www.cekura.ai/blogs/open-source-tts)  
> 144. Best Open Source Self-Hosted Text-to-Speech Models in 2026, [https\://pinggy.io/blog/best\_open\_source\_self\_hosted\_text\_to\_speech\_models/](https://pinggy.io/blog/best_open_source_self_hosted_text_to_speech_models/)  
> 145. Best open source speech-to-text (STT) model in 2026 ... \- Northflank, [https\://northflank.com/blog/best-open-source-speech-to-text-stt-model-in-2026-benchmarks](https://northflank.com/blog/best-open-source-speech-to-text-stt-model-in-2026-benchmarks)  
> 146. Preços do Azure Speech in Foundry Tools, [https\://azure.microsoft.com/pt-br/pricing/details/speech/](https://azure.microsoft.com/pt-br/pricing/details/speech/)  
> 147. Azure speech API pricing and models \- Developers Digest, [https\://www\.developersdigest.tech/models/speech/azure](https://www.developersdigest.tech/models/speech/azure)  
> 148. ChatGPT, Gemini ou Claude: quanto custa cada IA no Brasil e qual, [https\://exame.com/inteligencia-artificial/chatgpt-gemini-ou-claude-quanto-custa-cada-ia-no-brasil-e-qual-vale-a-pena/](https://exame.com/inteligencia-artificial/chatgpt-gemini-ou-claude-quanto-custa-cada-ia-no-brasil-e-qual-vale-a-pena/)  
> 149. Dólar cai e fecha a R\$ 5,91 após aprovação do ajuste fiscal, [https\://gauchazh.clicrbs.com.br/viral/noticia/2026/11/dolar-hoje-siga-ao-vivo-o-valor-da-cotacao-cmwun7b8100hg016mgvlsgeg8.html](https://gauchazh.clicrbs.com.br/viral/noticia/2026/11/dolar-hoje-siga-ao-vivo-o-valor-da-cotacao-cmwun7b8100hg016mgvlsgeg8.html)  
> 150. Introducing Gemini 3.8 Live and 3.8 Live Extended Thinking, [https\://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-3-8-live-gemini-3-8-live-extended-thinking/](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-3-8-live-gemini-3-8-live-extended-thinking/)  
> 151. Best AI English Speaking Practice Apps 2026 (Free & Paid) \- TalkDrill, [https\://www\.talkdrill.com/blog/compare/best-ai-english-speaking-apps-2026/](https://www.talkdrill.com/blog/compare/best-ai-english-speaking-apps-2026/)  
> 152. Best AI Language Learning Apps in 2026: ChatGPT Voice vs Gemini, [https\://medium.com/@thehumanmode/best-ai-language-learning-apps-in-2026-chatgpt-voice-vs-gemini-live-vs-speak-vs-praktika-d4ba80b68560](https://medium.com/@thehumanmode/best-ai-language-learning-apps-in-2026-chatgpt-voice-vs-gemini-live-vs-speak-vs-praktika-d4ba80b68560)  
> 153. ChatGPT Voice \| OpenAI Help Center, [https\://help.openai.com/en/articles/20001274-chatgpt-voice](https://help.openai.com/en/articles/20001274-chatgpt-voice)  
> 154. 11 Best AI Language Learning Tools in 2026 (Compared) \- Fast.io, [https\://fast.io/resources/best-ai-for-language-learning-2026/](https://fast.io/resources/best-ai-for-language-learning-2026/)  
> 155. ELSA Speak vs ChatGPT for English (2026) \- TalkDrill, [https\://www\.talkdrill.com/blog/compare/elsa-speak-vs-chatgpt-english/](https://www.talkdrill.com/blog/compare/elsa-speak-vs-chatgpt-english/)  
> 156. GPT-Live-1.1 is rolling out with new voices and better accents, [https\://community.openai.com/t/gpt-live-1-1-is-rolling-out-with-new-voices-and-better-accents/1406704/42](https://community.openai.com/t/gpt-live-1-1-is-rolling-out-with-new-voices-and-better-accents/1406704/42)  
> 157. The best AI apps to practice speaking English (2026) \- Teacher AI, [https\://www\.yourteacher.ai/best-apps-to-practice-speaking/english/](https://www.yourteacher.ai/best-apps-to-practice-speaking/english/)  
> 158. See the latest updates on Langua \- LanguaTalk Knowledge Base, [https\://support.languatalk.com/article/152-see-the-latest-updates-on-langua](https://support.languatalk.com/article/152-see-the-latest-updates-on-langua)  
> 159. Best AI Apps to Learn English in 2026 (Reviewed & Compared), [https\://praktika.ai/blog/best-ai-apps-to-learn-english](https://praktika.ai/blog/best-ai-apps-to-learn-english)  
> 160. Speak Review (2026): Pricing & Alternatives \| Stork.AI, [https\://www\.stork.ai/en/speak](https://www.stork.ai/en/speak)  
> 161. Speak App Review: Does AI Speaking Practice Actually Work? \- Aipilot, [https\://aipilotsg.com/blogs/news/speak-app-review-does-ai-speaking-practice-actually-work](https://aipilotsg.com/blogs/news/speak-app-review-does-ai-speaking-practice-actually-work)  
> 162. Speak App Review: Is It Worth It for English? \[2026\] \- Practice Me, [https\://practiceme.app/vs/speak](https://practiceme.app/vs/speak)  
> 163. Top 10 AI-based language learning apps 2026 \- Borderset, [https\://www\.borderset.com/blogs/posts/top-10-ai-language-learning-apps-2026](https://www.borderset.com/blogs/posts/top-10-ai-language-learning-apps-2026)  
> 164. I Tested 6 AI Language Learning Apps in 2026 Here Are My Honest, [https\://www\.reddit.com/r/AI\_language\_learners/comments/1t8b5c2/i\_tested\_6\_ai\_language\_learning\_apps\_in\_2026\_here/](https://www.reddit.com/r/AI_language_learners/comments/1t8b5c2/i_tested_6_ai_language_learning_apps_in_2026_here/)  
> 165. Duolingo Max vs Speak vs Praktika for speaking : r/languagelearning, [https\://www\.reddit.com/r/languagelearning/comments/1pxvr2f/duolingo\_max\_vs\_speak\_vs\_praktika\_for\_speaking/](https://www.reddit.com/r/languagelearning/comments/1pxvr2f/duolingo_max_vs_speak_vs_praktika_for_speaking/)  
> 166. Superfluent Review: The AI Conversation App for Intermediate and, [https\://www\.bestailanguagelearning.com/blog/superfluent-review-intermediate-advanced-learners/](https://www.bestailanguagelearning.com/blog/superfluent-review-intermediate-advanced-learners/)  
> 167. AI Pronunciation Scoring Compared: Trancy vs Speak vs ELSA in, [https\://www\.trancy.org/blog/ai-pronunciation-scoring-compared-trancy-vs-speak-vs-elsa-in-2026-35b9d2252005816bb5bdd205875c930f](https://www.trancy.org/blog/ai-pronunciation-scoring-compared-trancy-vs-speak-vs-elsa-in-2026-35b9d2252005816bb5bdd205875c930f)  
> 168. Best AI Pronunciation Apps (2026): 8 Compared \- AIToolsBakery, [https\://aitoolsbakery.com/blog/best-ai-pronunciation-apps/](https://aitoolsbakery.com/blog/best-ai-pronunciation-apps/)  
> 169. Best English Pronunciation Apps in 2026 \[Reviewed\] \- Practice Me, [https\://practiceme.app/blog/best-english-pronunciation-apps](https://practiceme.app/blog/best-english-pronunciation-apps)  
> 170. BoldVoice Review 2026: Price, Accent Coaching, vs ELSA \- Slova, [https\://getslova.com/blog/boldvoice-review/](https://getslova.com/blog/boldvoice-review/)  
> 171. BoldVoice VS ELSA Speak? : r/EnglishLearning \- Reddit, [https\://www\.reddit.com/r/EnglishLearning/comments/1idkmpt/boldvoice\_vs\_elsa\_speak/](https://www.reddit.com/r/EnglishLearning/comments/1idkmpt/boldvoice_vs_elsa_speak/)  
> 172. Elsa Speak vs. BoldVoice review 2025 \- YouTube, [https\://www\.youtube.com/watch?v=RP\_fnp1oklg](https://www.youtube.com/watch?v=RP_fnp1oklg)  
> 173. 6 Best Apps to Improve English Pronunciation (2026) \- TalkDrill, [https\://www\.talkdrill.com/blog/compare/best-apps-english-pronunciation/](https://www.talkdrill.com/blog/compare/best-apps-english-pronunciation/)  
> 174. Speechling Reviews \- Read Customer Reviews of Speechling.com, [https\://speechling.tenereteam.com/](https://speechling.tenereteam.com/)  
> 175. 5 Best Apps for Learning French in 2026 (Tested, With Prices), [https\://languagetsar.com/5-best-apps-for-learning-french/](https://languagetsar.com/5-best-apps-for-learning-french/)  
> 176. Best AI for Learning Languages \- Simplilearn.com, [https\://www\.simplilearn.com/learning-languages-with-ai-article](https://www.simplilearn.com/learning-languages-with-ai-article)  
> 177. English Conversation: Episoden \- Apps on Google Play, [https\://play.google.com/store/apps/details?id=com.episoden.app](https://play.google.com/store/apps/details?id=com.episoden.app)  
> 178. Tandem vs HelloTalk \- SpeakDuo, [https\://www\.speakduo.com/blog/tandem-vs-hellotalk](https://www.speakduo.com/blog/tandem-vs-hellotalk)  
> 179. Episoden Mini Review: Free English Speaking Practice, [https\://www\.alllanguageresources.com/episoden/](https://www.alllanguageresources.com/episoden/)  
> 180. How to Join \- Toastmasters International, [https\://www\.toastmasters.org/membership/how-to-join](https://www.toastmasters.org/membership/how-to-join)  
> 181. Programas Educacionais \- Toastmasters Brasil, [https\://www\.toastmasterbrasilusa.org/programas](https://www.toastmasterbrasilusa.org/programas)  
> 182. Quanto Custa Curso de Inglês Online? Preços 2026 \- Inglês Review, [https\://inglesreview.com.br/quanto-custa-curso-de-ingles-online/](https://inglesreview.com.br/quanto-custa-curso-de-ingles-online/)  
> 183. Italki ou Preply: qual plataforma de idiomas vale mais a pena?, [https\://www\.eurodicas.com.br/italki-ou-preply/](https://www.eurodicas.com.br/italki-ou-preply/)  
> 184. Preço \- Cambly, [https\://www\.cambly.com/en/subscribe?lang=pt](https://www.cambly.com/en/subscribe?lang=pt)  
> 185. Top AI Language Learning Apps in 2026 – Honest Review & Ranking, [https\://www\.reddit.com/r/AI\_language\_learners/comments/1t2x7kr/top\_ai\_language\_learning\_apps\_in\_2026\_honest/](https://www.reddit.com/r/AI_language_learners/comments/1t2x7kr/top_ai_language_learning_apps_in_2026_honest/)  
> 186. I Tested 5 AI Language Learning Apps for 30 Days. Here is My, [https\://www\.reddit.com/r/AI\_language\_learners/comments/1ua30gx/i\_tested\_5\_ai\_language\_learning\_apps\_for\_30\_days/](https://www.reddit.com/r/AI_language_learners/comments/1ua30gx/i_tested_5_ai_language_learning_apps_for_30_days/)  
> 187. Translate, and \-Whisper: new SOTA realtime voice APIs \- Latent Space, [https\://latent.space/p/ainews-gpt-realtime-2-translate-and/](https://latent.space/p/ainews-gpt-realtime-2-translate-and/)  
> 188. 2025 language learning reflections \+ 2026 goals : r/languagelearning, [https\://www\.reddit.com/r/languagelearning/comments/1pyrq31/2025\_language\_learning\_reflections\_2026\_goals/](https://www.reddit.com/r/languagelearning/comments/1pyrq31/2025_language_learning_reflections_2026_goals/)  
> 189. Sycophancy in AI: the risk of complacency \| SciELO in Perspective, [https\://blog.scielo.org/en/2026/03/13/sycophancy-in-ai-the-risk-of-complacency/](https://blog.scielo.org/en/2026/03/13/sycophancy-in-ai-the-risk-of-complacency/)  
> 190. Realtime Prompting Guide \- OpenAI Developers, [https\://developers.openai.com/cookbook/examples/realtime\_prompting\_guide](https://developers.openai.com/cookbook/examples/realtime_prompting_guide)  
> 191. The effectiveness of computer‐assisted pronunciation training, [https\://www\.researchgate.net/publication/332046193\_The\_effectiveness\_of\_computer-assisted\_pronunciation\_training\_A\_meta-analysis](https://www.researchgate.net/publication/332046193_The_effectiveness_of_computer-assisted_pronunciation_training_A_meta-analysis)  
> 192. EFFECTS OF AUTONOMOUS SHADOWING PRACTICE ON ORAL, [https\://hammer.purdue.edu/ndownloader/files/34836438](https://hammer.purdue.edu/ndownloader/files/34836438)

---

## K2 · Arquitetura BYOK e Roadmap para um Sistema Avançado de Aprendizado Oral de Idiomas

**Em dezembro de 2026, nenhum projeto open source ou plataforma BYOK (*Bring Your Own Key*) pronta reúne, sozinha, todos os requisitos para levar um aprendiz adulto do intermediário ao domínio oral C1–C2.** Os projetos mais maduros do ecossistema resolvem peças valiosas em separado — currículo CEFR e voz via WebSocket no **FreeLingo**, ferramentas agênticas de memória no **OpenLingo**, diagnóstico fonético por IPA e regravação em *takes* no **SpeaKoach**, transcrição estritamente literal e *drills* de pares mínimos no **Local AI English Tutor**, e *mastery gates* com episódios de revisão no **Sotto** —, mas nenhum integra simultaneamente conversação de baixa latência, suporte duplo **OpenRouter \+ Chave Direta OpenAI**, auditoria acústico-fonética sem alucinação de LLM, retreinamento oral das mesmas frases com **FSRS-6/7** e reinjeção automática dos erros nas conversas seguintes1.  
Para evitar construir infraestrutura do zero e unir todos esses benefícios no menor tempo possível, a estratégia mais sólida consiste em uma arquitetura de **Base-Mãe \+ Transplantes Modulares**: iniciar fazendo *fork* do **artcc/freelingo** (Next.js 16 \+ FastAPI Python \+ PostgreSQL 16 \+ Redis 7, com 1.347 commits ativos)2 — que já entrega currículo estruturado A1–C2, nivelamento determinístico, memória controlada, WebSockets de voz, jogos determinísticos de correção e banco relacional — e evoluí-lo em seis etapas incrementais (**Fase 0 à Fase 5**, ao longo de 12 semanas). Essa evolução acopla **LiveKit WebRTC (borda em São Paulo \+ *Agent Worker* em us-east) com Pipecat**, roteamento duplo **OpenRouter \+ OpenAI Direta**, auditoria paralela com **AssemblyAI-STT-3.7** (transcrição literal) e **Azure AI Speech \+ Speechace v9 Premium** (diagnóstico fonético e prosódico objetivo), além de um **Ciclo Fechado de Retreinamento Oral com FSRS-6/7 e Grafo de Erros em pgvector**2. Caso você queira manter a liberdade de comercializar o sistema em código fechado sem obrigações AGPL-3.0, o relatório detalha também a rota alternativa sob licença MIT partindo do **pretzelai/openlingo** acoplado a um microserviço Python de voz e fonética2.  
Mesmo sem restrição de orçamento, três condicionantes técnicos e pedagógicos verificados em dezembro de 2026 precisam guiar o projeto desde o primeiro dia: (1) a documentação do **OpenRouter não contempla endpoints WebSocket Realtime Speech-to-Speech** (o streaming de áudio ocorre via HTTP/SSE), tornando o desenho **Dual-Key (OpenRouter \+ OpenAI Direta)** necessário para combinar o melhor ecossistema multimodelo com conversação *full-duplex* nativa14; (2) modelos legados de áudio da OpenAI usados em repositórios conhecidos como OpenLingo e EchoWise (gpt-4o-mini-tts, tts-1, tts-1-hd, whisper-1 e gpt-4o-transcribe) têm **desligamento agendado pela OpenAI para 6 de janeiro e 26 de fevereiro de 2027**, exigindo substituição imediata3; e (3) **a prática exclusiva com IAs tende a estabilizar após 8 a 12 semanas por ausência de risco social**, razão pela qual a última fase integra a geração automática de dossiês de erros para calibrar interações humanas reais (Episoden, Toastmasters e sessões pontuais com professor certificado CELTA/DELTA)1.

### K2 · 1. Auditoria dos Projetos Open Source e Self-Hosted BYOK (Dezembro de 2026)

Entre 2024 e o fim de 2026, o ecossistema de código aberto para aprendizado de idiomas evoluiu de simples interfaces sobre APIs de chat para plataformas completas com bancos relacionais, trilhas CEFR e alinhamento fonético local1. Ainda assim, cada projeto otimizou um eixo específico — currículo estruturado, fonética, privacidade offline ou conversação casual — deixando lacunas estruturais quando avaliados frente aos nove requisitos de um sistema BYOK completo de domínio oral.  

> 📊 **Gráfico K2-1 (transcrição) — Nenhum projeto pronto reúne voz em tempo real, CAPT fonético e FSRS-6/7.**
> *Blueprint:* FreeLingo (base-mãe) + SpeaKoach (IPA/GOP) + OpenLingo (9 tools) + Local AI Tutor (ASR literal) + FSRS-6/7 (upgrade do SRS).
> Legenda: ✓ nativo · ◐ parcial/requer adaptação · — ausente. Um ponto vermelho marca um alerta (deprecação, licença ou plataforma).
>
> | Projeto (papel · stack · licença) | OpenRouter BYOK | OpenAI BYOK | Voz real-time | CAPT fonético | ASR literal | SRS FSRS/SM-2 | Retreino falado | CEFR e memória | Manutenção |
> | :-- | :-- | :-- | :-- | :-- | :-- | :-- | :-- | :-- | :-- |
> | **FreeLingo** (base-mãe recomendada · Next.js16/FastAPI/PG16 · AGPL-3.0) | ◐ Adaptável | ✓ Responses | ✓ WebSocket | — | ◐ Whisper | ◐ SM-2 | ◐ Mini-jogos | ✓ A1–C2 | ✓ 1.347 commits |
> | **OpenLingo** (alternativa MIT · doador · Next.js16/Bun/AI SDK 6 · MIT) | ◐ AI SDK 6 | ✓ Nativo 🔴 | ◐ Turnos 🔴 | — | — | ◐ SM-2 | ◐ 9 exercícios | ✓ 9 tools | ✓ 191 commits |
> | **SpeaKoach** (doador CAPT fonético · FastAPI/React/Wav2Vec2 · MIT) | ✓ Nativo UI | ✓ Nativo UI | ◐ Por takes | ✓ IPA + GOP | ✓ Alinhado | — | ✓ Re-takes | — | ✓ Ativo |
> | **Sotto** (candidata pedagógica · Next.js/PG/Redis/Tauri-Rust · PolyForm NC) | ◐ v1 compat | ✓ Nativo | ◐ Gravação | — | — | ◐ SM-2 | ◐ Ensaio | ✓ 5 CEFR | ◐ Lic. NC 🔴 |
> | **Local AI English Tutor** (doador ASR e drills · Python 3.11/CustomTkinter · sem licença) | — Offline | — Offline | — Push-to-talk | ◐ Pares mínimos | ✓ Literal | ◐ Exporta Anki | ✓ Shadowing | ◐ Erros | ◐ Só Windows 🔴 |
> | **EchoWise** (doador UX e scoring · Tauri 2/React 18/SQLite · MIT) | — | ✓ GPT-5 | ◐ Bolhas | — | — | — Rejeita | ◐ Destaques | ◐ 5 níveis | ✓ 94% cobertura |
> | **SpeakTosi Mini** (doador avatar e revisão · Electron/FastAPI/MuseTalk · MIT) | ◐ Compatível OAI | ✓ Nativo | ✓ Avatar RT | — | — | — | ◐ Revisão | ◐ Local | ◐ GPU 12 GB |
> | **asbplayer + Anki** (doador mineração e SRS · extensão Chrome/Web/AnkiConnect · open source) | — | — | — | ◐ Pitch/Yomitan | — | ✓ Anki/FSRS | ◐ Repetição | ◐ Sync Anki | ✓ Ativo |
>
> **4 módulos doadores para transplante na base-mãe:**
> - **SpeaKoach (MIT):** motor acústico Wav2Vec2 IPA + alinhador forçado CTC + GOP, e regravação por *takes*.
> - **OpenLingo (MIT):** 9 *tools* de memória agêntica (read/rewriteMemory, srs, createUnit) + dicionários CEFR.
> - **Local AI Tutor (padrão):** transcrição literal estrita via faster-whisper e drills de shadowing e pares mínimos.
> - **asbplayer + Anki (SRS):** mineração de frases com áudio real e substituição do SM-2 por FSRS-6/7 via AnkiConnect.
>
> *Fontes do gráfico:* GitHub de FreeLingo, OpenLingo, SpeaKoach, Sotto, Local AI English Tutor, EchoWise, SpeakTosi Mini e asbplayer.

A tabela a seguir detalha a stack, o licenciamento, o grau de compatibilidade BYOK e o papel exato de cada um dos oito projetos verificados na construção da arquitetura integrada:

| Projeto (GitHub) | Stack e Licença | Suporte BYOK (OpenRouter / OpenAI) | Voz e Diagnóstico Acústico (CAPT) | Flashcards / SRS e Retreinamento | Papel na Arquitetura Integrada |
| :---- | :---- | :---- | :---- | :---- | :---- |
| **artcc/freelingo** (327★, 1.347 commits)2 | Next.js 16 \+ **FastAPI (Python)** \+ Postgres 16 \+ Redis 7 \+ Docker. **AGPL-3.0** (licença comercial disponível)2. | OpenAI (Responses API \+ Realtime TTS \+ gpt-transcribe), Anthropic, DeepSeek, Ollama. **Sem OpenRouter nativo**2. | Voz em tempo real via /ws/conversation \+ /realtime outbound; 50 role-plays; **sem CAPT fonético**2. | **SM-2** ligado às aulas \+ mini-games *Error Detective* e *Sentence Order*; memória global controlada2. | **Base-Mãe Recomendada** (uso pessoal): backend Python acopla direto com Pipecat/LiveKit, py-fsrs e CAPT. |
| **pretzelai/openlingo** (222★, 191 commits)3 | Next.js 16 \+ React 19 \+ Bun \+ Postgres 16 (Drizzle) \+ Vercel AI SDK 6\. **MIT**3. | OpenAI, Anthropic, Google. Sem OpenRouter pronto, mas Vercel AI SDK 6 suporta @openrouter/ai-sdk-provider3. | STT Whisper \+ TTS gpt-4o-mini-tts (**deprecados jan–fev/2027**); sem streaming full-duplex nem CAPT3. | **SM-2** \+ 9 ferramentas agênticas (addMemory, srs, createUnit, readArticle) \+ 9 exercícios3. | **Base Alternativa MIT** ou **Doador** das ferramentas agênticas e tradução adaptativa de artigos web. |
| **wzsyyh/SpeaKoach**6 | **Python FastAPI** \+ React \+ Docker (faster-whisper \+ wav2vec2 IPA \+ CTC aligner \+ GOP). **MIT**6. | **BYOK universal na UI:** OpenRouter, OpenAI, Anthropic, Gemini, DeepSeek, Ollama6. | **Melhor módulo CAPT local open source:** IPA esperado vs. ouvido, GOP, ritmo, pausas, marcação âmbar/vermelha6. | **Sem SRS/cards** (*Favourites* apenas planejado); **excelente fluxo de *takes* \+ 3 registros** (*casual/native/formal*)6. | **Doador Principal de CAPT/UX:** transplantar fluxo de regravação em *takes*, 3 registros e fallback GOP local. |
| **affromero/Sotto**5 | Next.js \+ Postgres \+ Redis \+ Prisma \+ Tauri \+ CLI Rust (ratatui). **PolyForm Noncommercial**5. | BYOK criptografado (Sidedoor): OpenAI (1 chave para tudo), endpoints /v1 compatíveis e agentes SSH5. | Gravação STT \+ episódios TTS (Kokoro local ou OpenAI); **sem conversa em tempo real nem CAPT**5. | **SM-2** em grafo de memória \+ *mastery gates* \+ aulas e episódios de áudio gerados das **suas notas**5. | **Doador Conceitual:** padrão de *mastery gates*, contexto pessoal e podcast diário com cards vencidos. |
| **mauroturner/local-ai-english-tutor**4 | Python 3.11 \+ CustomTkinter (Windows 10/11). **Sem licença declarada no repositório**4. | **Sem BYOK/cloud** (estritamente offline: faster-whisper \+ Ollama \+ Piper)4. | Push-to-talk; **transcrição estritamente literal** (zero reescrita), contador de *fillers*, drills de shadowing/pares mínimos4. | Sem SRS interno; **exportação direta de erros ao Anki**, limite de 1 erro crítico por turno \+ relatório final1. | **Doador Pedagógico:** regras de transcrição literal, contagem de muletas e modo *drills* isolado. |
| **hujiulin/EchoWise**16 | Tauri 2 (Rust) \+ React 18 \+ SQLite local. **MIT**16. | OpenAI (gpt-5, gpt-4o-transcribe, gpt-4o-mini-tts) e Azure OpenAI. Sem OpenRouter16. | Mensagens de voz assíncronas (não full-duplex); sem CAPT; usa modelos STT/TTS deprecados em 202716. | **Rejeita SRS e drills** por filosofia; oferece nota discreta 1–100 (5 faixas), *Confidence Trend* e lista *"worth revisiting"*16. | **Doador de UX:** painel *Confidence Trend* (média móvel de 5 frases) e feedback discreto pós-turno. |
| **speaktosi/ai-english-tutor**20 | Electron \+ FastAPI \+ MuseTalk \+ CosyVoice2 \+ Whisper (Windows \+ GPU ≥12 GB VRAM). **MIT**20. | Qualquer endpoint OpenAI Chat Completions compatível (OpenAI, DeepSeek, Qwen, local/OpenRouter)20. | Avatar fotorrealista com sincronia labial (MuseTalk) e voz clonada local (CosyVoice2); sem CAPT20. | **Sem SRS/flashcards**; revisão de fim de sessão (acertos, 1 frase mais natural, próximos passos)20. | Opcional na Fase 5 para shadowing com pistas visuais faciais (correlacionadas a maior precisão em estudo fMRI de 2026\)1. |
| **asbplayer \+ Anki (FSRS-6/7)**1 | Extensão Chrome/Web (AGPL-3.0) \+ Anki Desktop/Mobile \+ anki-connect-server1. | Não aplicável (ecossistema de imersão e revisão). | Repetição automática de legendas e reprodução condensada (ideal para shadowing de 5–8 reps)1. | **Referência consolidada de FSRS-6/7** \+ mineração de frases reais de Netflix/YouTube com áudio nativo1. | **Satélite Bidirecional:** alimenta o tutor com frases reais de vídeo e sincroniza revisões móveis. |

#### K2 · Por que o artcc/freelingo é a Melhor Base-Mãe (e Quando Escolher o pretzelai/openlingo)

A decisão entre **artcc/freelingo** e **pretzelai/openlingo** define o esforço de engenharia nos primeiros dois meses. Para uma instalação pessoal com prioridade máxima em **qualidade de voz, diagnóstico acústico real e velocidade de iteração**, o **artcc/freelingo** oferece três vantagens concretas. Primeiro, seu backend é em **Python/FastAPI**, a mesma linguagem nativa de toda a pilha de ponta de áudio e fonética em 2026 — **Pipecat**, **LiveKit Agents**, **py-fsrs \+ fsrs-optimizer**, **Azure AI Speech SDK**, motor Wav2Vec2/CTC/GOP do **SpeaKoach** e **OpenPronounce**2. Integrar esses componentes diretamente no backend existente evita duplicar runtimes e filas de serialização. Segundo, o repositório apresenta manutenção altamente ativa (1.347 commits, com migração recente do áudio OpenAI para **Realtime TTS e gpt-transcribe** em novembro de 2026\) e já resolve autenticação JWT com refresh rotacionado em Redis 7, roteamento WebSocket /ws/conversation, 20 variantes linguísticas com currículo CEFR A1–C2, teste de nivelamento determinístico, 50 role-plays de voz, memória global controlada pelo usuário e jogos determinísticos de correção2. Terceiro, esse alicerce economiza meses de engenharia repetitiva para que seu esforço vá diretamente ao motor de voz, ao CAPT e ao ciclo fechado FSRS.  
A limitação do FreeLingo é sua licença **AGPL-3.0** — totalmente gratuita para auto-hospedagem pessoal, mas incompatível com distribuição comercial fechada sem licenciamento separado2. Caso você planeje transformar o sistema em SaaS proprietário no futuro, a rota alternativa limpa sob licença **MIT** é iniciar pelo **pretzelai/openlingo** (Next.js 16 \+ Bun \+ Drizzle ORM \+ Vercel AI SDK 6), adotar @openrouter/ai-sdk-provider e **ts-fsrs v6** (que já inclui suporte ao **FSRS-7** e otimizador em Rust/WASM) em TypeScript, e isolar o pipeline LiveKit/Pipecat \+ CAPT em um único microserviço Python dedicado3. Já o **Sotto** deve permanecer estritamente como referência conceitual, pois sua licença **PolyForm Noncommercial** não é open source OSI e restringe uso comercial5.

### K2 · 2. A Stack BYOK de Ponta: Arquitetura Dual-Key e Três Trilhas Paralelas

A evidência científica de 2025–2026 em Aquisição de Segunda Língua (SLA) e engenharia de voz demonstra por que **um modelo conversacional generalista não deve acumular o papel de interlocutor e de juiz fonético**1. Auditorias documentaram três gargalos estruturais: (1) modelos de ASR padrão corrigem silenciosamente desvios gramaticais e removem hesitações para recuperar a intenção do falante (*normalização por intenção*, apontada pela equipe de ML do Speak)1; (2) em preprint de junho de 2026 (Wang & Sun), LLMs avaliando pronúncia produziram **39,6%** de diagnósticos com raciocínio aparentemente coerente que sustentava notas incorretas baseadas em estereótipos, enquanto um preprint de novembro de 2026 observou que modelos multimodais convergiram a transcrição fonética para o inglês americano padrão, tendo falantes brasileiros apresentado a menor preservação de variação real (**razão de convergência de 0,152**, embora o estudo ressalve não ter testado estatisticamente a diferença entre grupos)1; e (3) um estudo na *Science* (Cheng et al., 2026\) constatou que 11 LLMs de ponta validam ações do usuário **50% mais do que humanos** (*sycophancy*), suprimindo a fricção corretiva indispensável para avançar de B2 a C1–C21.  
A arquitetura proposta neutraliza essas falhas bifurcando o fluxo bruto de áudio em **três trilhas assíncronas paralelas** sobre um roteador **Dual-Key (OpenRouter \+ OpenAI Direta)**, conforme resumido na tabela estrutural abaixo:

| Camada / Trilha | Componentes e Provedores | Função Arquitetural no Fluxo de Dados |
| :---- | :---- | :---- |
| **Interface Web e Estúdio** | Fork **artcc/freelingo** (Next.js 16 \+ React \+ Zustand) \+ componentes de **Estúdio de *Takes*** inspirados no SpeaKoach2. | Captura microfone via WebRTC, exibe alternador Cascata/Full-Duplex, conduz revisões faladas FSRS e permite regravação em *takes* com marcação IPA2. |
| **Transporte e Bifurcação WebRTC** | **LiveKit Cloud** (nó de borda em São Paulo → *Agent Worker* em us-east Ashburn) \+ **Pipecat** (ParallelPipeline, Pipecat Flows, Smart Turn v3.2)8. | Estabelece canal WebRTC de baixíssimo *jitter* e duplica cada *frame* bruto de áudio do usuário simultaneamente para a Trilha 1 (diálogo) e a Trilha 2 (auditoria)8. |
| **Trilha 1 — Diálogo em Tempo Real** | **Modo A (Cascata via OpenRouter):** Deepgram Flux (ou AssemblyAI Universal 3.6 Pro / ElevenLabs Scribe v3 Live) → claude-sonnet-4.6 ou gemini-3.1-flash-lite → Cartesia Sonic 3.6 / ElevenLabs v4 Turbo28. **Modo B (Full-Duplex via OpenAI Direta):** gpt-realtime-2.1 \+ semantic\_vad15. | Mantém conversa fluida com prompts anti-bajulação e autorreparo (Modo A) ou sprints de fluência 4/3/2 sub-500 ms (Modo B), sem nunca improvisar notas fonéticas1. |
| **Trilha 2 — Auditoria Literal e CAPT** | **Transcrição Verbatim:** AssemblyAI-STT-3.7 (disfluencies: true, format\_text: false)12. **CAPT Acústico:** Azure AI Speech SDK (brazilsouth, fonemas IPA \+ prosódia) \+ Speechace API v9 (score/text e score/speech) \+ fallback local SpeaKoach6. | Preserva hesitações (*um/uh*), falsos inícios e repetições; mede objetivamente fonemas esperados vs. ouvidos, estresse silábico, pausas e banda CEFR sem interferir na latência da conversa12. |
| **Trilha 3 — Memória, Evolução e FSRS** | **Diagnóstico Pós-Sessão:** OpenRouter (claude-fable-5.2 / gpt-6.2-astra em JSON Schema; painel mensal OpenRouter Fusion)36. **Persistência:** PostgreSQL 16 \+ pgvector (Grafo de Erros PB→EN) \+ **py-fsrs** (FSRS-6 \+ otimizador) \+ ponte bidirecional **Anki / asbplayer**10. | Cruza transcrição literal, JSON acústico e histórico vetorial para gerar *spoken cards* multimodais, agendar retreinamento oral e reinjetar frases vencidas nos role-plays seguintes1. |

#### K2 · 2.1. Transporte e Topologia Geográfica para Usuários em São Paulo

Na camada de orquestração em tempo real, **LiveKit Agents (v1.8.3+, Apache 2.0)** e **Pipecat (v1.11.0+, BSD-2-Clause)** não precisam ser mutuamente excludentes40. Como o Pipecat oferece transporte nativo LiveKit (LiveKitTransport), você combina o servidor WebRTC SFU em Go do LiveKit (usado em escala por ChatGPT Voice, Grok e Tesla) com a flexibilidade de *frames* do **ParallelPipeline**, a máquina de estados em YAML **Pipecat Flows** (ideal para temporizar rodadas 4/3/2 e sequências de drill) e o detector de turno por áudio **Smart Turn v3.2** (modelo ONNX int8 de 8 MB em 23 idiomas sob BSD-2-Clause)8.  
Para quem acessa de São Paulo, a escolha da região do *Agent Worker* determina centenas de milissegundos de latência percebida. O LiveKit Cloud possui nó de comunicação em tempo real no Brasil (São Paulo), mas suas regiões oficiais de deploy de *Agent Workers* são **us-east (Ashburn, Virgínia)**, eu-central (Frankfurt) e ap-south (Mumbai) — não há deploy gerenciado de *Agent Worker* em São Paulo9. Longe de ser uma desvantagem, essa separação produz a **topologia de menor latência para APIs hospedadas nos EUA**: o áudio do navegador entra no nó WebRTC de São Paulo e segue até o *Worker* em Ashburn, que conversa a poucos milissegundos com Deepgram, AssemblyAI, OpenRouter, OpenAI, Cartesia e ElevenLabs33. Dessa forma, o trajeto submarino Brasil↔EUA (\~115 ms RTT) ocorre apenas **uma vez na ida e uma vez na volta (\~130 ms)**, evitando o antipadrão de hospedar um *Worker* em São Paulo fazendo três chamadas sequenciais internacionais (STT → LLM → TTS), que desperdiçaria cerca de **\+235 ms por turno**33. Já o ramo paralelo do **Azure AI Speech** pode operar diretamente na região **brazilsouth (São Paulo)** sem adicionar nenhum atraso à resposta falada35.

#### K2 · 2.2. Roteamento Dual-Key: OpenRouter + Chave Direta OpenAI

Operar com **OpenRouter** e **Chave Direta OpenAI** simultaneamente entrega o melhor de dois mundos: liberdade de trocar instantaneamente entre modelos de fronteira (Anthropic, Google, OpenAI, DeepSeek) com *prompt caching* e *Structured Outputs* no OpenRouter, somada ao acesso ao WebRTC full-duplex nativo da OpenAI que o OpenRouter não roteia14.

| Função Cognitiva | Provedor e Modelo Recomendado (Dez/2026) | Preço de Lista (por 1M tokens) e Desempenho Reportado | Justificativa Técnica |
| :---- | :---- | :---- | :---- |
| **Modo A — Turno de Voz (Nuance Pragmática e Anti-Bajulação)** | **OpenRouter:** anthropic/claude-sonnet-4.6 (Amazon Bedrock US)29 | US\$ 3,00 in / US\$ 15,00 out; cache read US\$ 0,30; TTFT médio **0,66 s** (73–82 tok/s); erro de saída estruturada 0,00–0,18%29. | Alta fidelidade a instruções anti-bajulação, naturalidade em negociações complexas e uso confiável de ferramentas29. |
| **Modo A — Turno de Voz (Baixa Latência em Sprints)** | **OpenRouter:** google/gemini-3.1-flash-lite (tier Priority) ou anthropic/claude-haiku-5.5 (esforço off/low)31 | Gemini 3.1 Flash Lite Priority: US\$ 0,45 / US\$ 2,70; TTFT P50 **0,47 s** (196 tok/s; 0,41–0,42 s na preview)31. Haiku 5.5: US\$ 0,10 / US\$ 0,50; TTFT P50 **0,72 s** (199 tok/s)49. | Reduz a resposta total da cascata para a faixa estimada de **750–800 ms** mantendo controle total das transcrições33. |
| **Modo A — Turno de Voz (Alternativa OpenAI Direta)** | **OpenAI Direta ou OpenRouter:** openai/gpt-6.2-sol (tier Fast)17 | Standard: US\$ 2,00 / US\$ 10,00; Fast: US\$ 4,00 / US\$ 20,00 (cache read US\$ 0,20); TTFT **0,89 s** (72 tok/s no OpenRouter)17. | Consolida faturamento direto na OpenAI com suporte a *explicit prompt caching* (TTL de 30 min ou 12h em modelos pós-GPT-5.6)17. |
| **Modo B — Conversação Full-Duplex (Fluência 4/3/2)** | **OpenAI Direta (WebRTC):** gpt-realtime-2.115 | Áudio: US\$ 32,00 in / US\$ 64,00 out por 1M tokens (\~US\$ 1,15/h in \+ US\$ 4,61/h out segundo a Artificial Analysis); latência estimada **\~440 ms**1. | Áudio-para-áudio nativo com **semantic\_vad**, respostas *out-of-band* (conversation: "none") e MCP nativo32. Indisponível via OpenRouter14. |
| **Diagnóstico Pós-Sessão, Cards e Grafo de Erros** | **OpenRouter:** anthropic/claude-fable-5.2 ou openai/gpt-6.2-astra (ou anthropic/claude-opus-5.5)38 | Fable 5.2 e GPT-6.2 Astra: US\$ 8,00 / US\$ 40,00 (cache read US\$ 0,20–0,40); Opus 5.5: US\$ 4,00 / US\$ 20,0038. | Raciocínio profundo fora do caminho crítico de voz para cruzar texto literal, JSON acústico e memória vetorial em JSON Schema estrito36. |
| **Auditoria Mensal de Nível CEFR** | **OpenRouter Fusion** (painel multimodelo em paralelo \+ juiz)37 | Soma do custo dos modelos do painel \+ modelo juiz37. | Mitiga o viés de um único modelo ao reavaliar seu avanço CEFR mensal e recalibrar o plano das quatro semanas seguintes37. |

Para extrair latência previsível e economia real no OpenRouter em conversas longas, quatro práticas da documentação oficial devem ser ativadas desde a Fase 1:

> 1. **Fixação de Cache KV por Sessão (session\_id):** Enviar um session\_id constante mantém um *pinning* sticky de 10 minutos no mesmo provedor, reduzindo tempo de *prefill* e custo de entrada em até **80%–90%**54. O *system prompt* e os schemas de ferramentas precisam permanecer byte-idênticos no início; informações dinâmicas (cards vencidos, data/hora) vão sempre ao final do contexto, e não se deve fixar provider.order manualmente (o que anula o roteamento sticky)54.  
> 2. **Reordenamento Suave por Latência e Achatamento de Fallback:** Configure provider.preferred\_max\_latency com corte P90 (ex.: {"p90": 1.2}), que promove hosts rápidos sem risco de erro 404 caso todos estejam sob carga; em listas de modelos intercambiáveis, combine com sort: {"by": "throughput", "partition": "none"} para evitar aguardar endpoints lentos do primeiro modelo antes de acionar o segundo54.  
> 3. **Validação Estrita de Schema:** Em todas as chamadas de extração de erros e criação de cards, envie response\_format: {"type": "json\_schema", ...} junto de provider.require\_parameters: true, filtrando apenas provedores que honram JSON Schema completo36.  
> 4. **Higiene de Saldo:** Mantenha o saldo da conta OpenRouter acima de US\$ 10 (e longe do teto configurado na chave), pois saldos de um único dígito disparam checagens síncronas adicionais de banco de dados e expiram o cache de borda, elevando a latência artificialmente54.

#### K2 · 2.3. Escuta Dupla (Streaming STT + Auditoria Verbatim) e Síntese de Voz (TTS)

Na camada de **Speech-to-Text (STT)**, separar o motor que controla o fluxo do diálogo do motor que audita seus vícios de fala resolve o conflito entre velocidade e fidelidade literal:

* **STT de Conversação em Tempo Real (Trilha 1):** O **Deepgram Flux** oferece detecção semântica de fim de turno embutida no próprio modelo acústico-linguístico — evitando cortes prematuros quando você faz pausas cognitivas no meio da frase —, com latência de **99 ms p50 / 165 ms p95** e 5,7% WER no benchmark independente da Coval (outubro de 2026\)30. Segundo levantamentos de preços de novembro de 2026, sua tarifa listada Pay As You Go é de **US\$ 0,0077/min** após o encerramento de descontos promocionais anteriores de US\$ 0,0065/min56. Como alternativas diretas na mesma interface Pipecat, o **AssemblyAI Universal 3.6 Pro** liderou a acurácia no benchmark da Coval (**2,2% WER**, 106 ms p50, US\$ 0,45/h), o **Qwen3 ASR Fast (Nari Labs)** apresentou o melhor equilíbrio velocidade/acurácia (2,6% WER, 45 ms p50, US\$ 0,12/h) e o **ElevenLabs Scribe v3 Live** (novembro de 2026\) destaca-se para falantes que alternam português e inglês (multilang\_mode: true, no\_verbatim: false por padrão e commit\_strategy: "turn\_prediction")30.  
* **STT de Auditoria Verbatim (Trilha 2):** Após cada turno, o áudio bruto é processado pelo **AssemblyAI-STT-3.7** (lançado em 18 de novembro de 2026, **US\$ 0,21/h**, sem cobrança extra por flags verbatim) com disfluencies: true e format\_text: false12. Em benchmarks publicados pela própria AssemblyAI (novembro de 2026), esse modo preserva *fillers* (*um/uh*), repetições, gaguejos, falsos inícios e contrações informais (*gonna/kinda*) com **Disfluency F1 de 75,0** (contra 34,1 desligado) e **Repetition F1 de 72,1**, além de 6,2% WER médio em conjuntos de *code-switching* (incluindo inglês-português) e erro mediano de marcação temporal de palavras de **39 ms**12. O **Speechmatics (Melia 1\)** (a partir de US\$ 0,24/h, 56 idiomas com *code-switching* automático) é uma alternativa robusta por rotular explicitamente cada hesitação com a tag disfluency no JSON (remove\_disfluencies: false por padrão)57.

Na camada de **Text-to-Speech (TTS)**, é imperativo descartar gpt-4o-mini-tts, tts-1 e tts-1-hd devido ao encerramento programado em **6 de janeiro de 2027**17. Os dois motores líderes de 2026 se complementam perfeitamente — com a ressalva metodológica de que as cifras anunciadas pelos fornecedores (\<90 ms a \~100 ms no servidor) divergem das medições independentes em nuvem por excluírem rede e silêncio inicial28:

* **Cartesia Sonic 3.6 (sonic-3.6):** Arquitetura *State Space Model* (SSM), atingiu **128 ms medianos** no *Humanness Index* da Vapi para o Sonic 3.5 (com rede inclusa) e **270 ms** no benchmark de streaming da Cekura para o Sonic 3.6 (incluindo 142 ms de silêncio inicial; naturalidade UTMOS 4,41)63. Seu grande diferencial pedagógico é o **controle fino de velocidade (0,6 a 1,5) e mais de 60 emoções em inglês** via tags ou generation\_config, somado à clonagem instantânea (10–60 s) e cancelamento na mesma conexão WebSocket — ideal para gerar áudios de retreinamento progressivo (0,75x → 1,0x → 1,15x)28. Em *barge-in*, o cliente deve descartar o buffer local imediatamente, pois testes da Cekura observaram o Sonic enviando \~764 ms residuais após a mensagem de parada63.  
* **ElevenLabs v4 Turbo (Text to Dialogue WebSocket):** No benchmark da Cekura, registrou o menor tempo de início em texto em streaming (**69 ms medianos**, contra 177 ms do Flash v2.5), maior acurácia em textos difíceis (79,9% vs. 74,9% do Sonic 3.6) e UTMOS 4,42 — embora tenha apresentado engasgos em 5% das frases e exija reabrir o WebSocket em interrupções (\~90 ms segundo testes do Micdrop)28. Sua biblioteca de **mais de 10.000 vozes em 90+ idiomas** torna o ElevenLabs imbatível para **Treino Fonético de Alta Variabilidade (HVPT)** com múltiplos sotaques (americano, britânico, australiano, indiano e europeu)1. Ambos operam na faixa de **US\$ 37–50 por milhão de caracteres** (\~US\$ 0,04/min de fala da IA)28.

#### K2 · 2.4. Auditoria Acústico-Fonética Paralela (CAPT — Evidência Real sem Alucinação)

Sem restrição de orçamento, a camada CAPT combina dois serviços comerciais líderes com um motor local de reserva, entregando JSON objetivo ao LLM apenas como explicador pedagógico1:

> 1. **Camada 1 — Azure AI Speech Pronunciation Assessment (SDK v1.35.0+):** Custa **US\$ 1,00/h \+ US\$ 0,30/h** para o adicional de prosódia, com **5 horas gratuitas/mês** no tier F0, e possui presença de serviço na região **brazilsouth (São Paulo)**1. Opera em modo **roteirizado** (ReferenceText preenchido, ideal para avaliar os cards falados) e **espontâneo** (ReferenceText="", com recomendação oficial da Microsoft de primeiro transcrever e depois avaliar como roteirizado quando se deseja máxima precisão sobre o texto falado)34. Devolve AccuracyScore, FluencyScore, CompletenessScore, ProsodyScore (exclusivo para en-US, sinalizando UnexpectedBreak, MissingBreak e Monotone), ErrorType (Omission, Insertion, Mispronunciation) e a lista IPA **NBestPhonemes**34. Exige obrigatoriamente o **Azure Speech SDK** (a API REST não suporta prosódia) e, em gravações contínuas \>30 s, requer comparação manual para *miscues* (EnableMiscue não atua em modo contínuo)34.  
> 2. **Camada 2 — Speechace API v9 (v9.17, plano Premium US\$ 125/mês para 10.000 unidades de 15 s):** É o diagnóstico mais abrangente para conectar pronúncia à evolução CEFR B2→C213. No endpoint score/text (include\_fluency=1, include\_intonation=1), devolve phone\_score\_list com sound\_most\_like, syllable\_score\_list com stress\_score e predicted\_stress\_level, faixa de entonação em Hertz (pitch\_range) e all\_pause\_list em intervalos de 10 ms13. No endpoint espontâneo score/speech, acrescenta articulation\_rate, mean\_length\_run, sub-métricas detalhadas de complexidade gramatical, colocações, idiomaticidade, conectivos de coerência e conversão direta para **cefr\_score (A0–C2)**, IELTS, PTE e TOEIC13. Caso queira testar uma alternativa focada especificamente em ligações entre palavras (*liaison*) e perda de explosão (*loss of plosion*), a **SpeechSuper API** (sent.eval.promax / speak.eval.pro, a partir de US\$ 20/mês) também cobre essas métricas68.  
> 3. **Camada 3 (Fallback Local / Privacidade):** A biblioteca Python pura do **wzsyyh/SpeaKoach** (MIT — faster-whisper \+ wav2vec2 IPA \+ alinhamento forçado CTC \+ GOP) ou o **Halleck45/OpenPronounce** (AGPL-3.0; \<=0.4 MIT), que roda apenas em CPU com correlação de Pearson de 0,85 (leitura) e 0,82 (fala livre) no corpus speechocean762, mas exige cautela por apresentar **54% de falsos positivos** (46% de precisão) em alertas isolados sobre falantes de mandarim1.

#### K2 · 2.5. Modelagem Quantitativa: Latência Estimada (São Paulo) e Orçamento BYOK

Para dimensionar a experiência real e o investimento mensal de um aprendiz baseado em São Paulo, modelamos a latência ponta-a-ponta por turno (combinando trânsito de cabo submarino SP↔Ashburn estimado em \~115 ms RTT com os benchmarks P50 de cada componente) e os custos BYOK em dois ritmos: **rotina consistente de 20h/mês** (\~40 min/dia de fala ativa) e **sprint intensivo B2→C1 de 40h/mês** (\~80 min/dia), convertidos à taxa de referência de 30 de novembro de 2026 (**US\$ 1,00 \= R\$ 5,57**, antes de IOF/spread bancário)1.  

> 📊 **Gráfico K2-2 (transcrição) — Worker em us-east corta 235 ms de latência e mantém o stack elite em R$ 22,70 por hora.**
> **Destaques:** 440 ms no Modo S2S OpenAI (gpt-realtime-2.1, WebRTC) · 799 ms na cascata rápida us-east (LiveKit SP→US + Gemini 3.1) · R$ 20–57/h de custo BYOK completo (cascata elite a ultra).
>
> **Painel 1: latência ponta a ponta por turno, a partir de SP (ms).** Limiares: 500 ms = conversa natural; 800 ms = limiar de pausa.
>
> | Configuração | Rede | STT/EOT | LLM ou S2S | TTS (TTFA) | Total |
> | :-- | :-: | :-: | :-: | :-: | :-: |
> | Modo B: OpenAI gpt-realtime-2.1 (WebRTC S2S) | 130 (1 salto SP↔EUA) | ~50* | 260 | — | **440** |
> | Modo A1c: LiveKit SP→US + Flux + Gemini 2.5 Flash Lite + ElevenLabs v4 Turbo | 130 | 99 | 410 | 110 | **749** |
> | Modo A1a: LiveKit SP→US + Flux + Gemini 3.1 Flash Lite + ElevenLabs v4 Turbo | 130 | 99 | 460 | 110 | **799** |
> | Modo A1b: LiveKit SP→US + Flux + Claude Sonnet 4.6 + Cartesia 3.6 | 130 | 99 | 645 | 128 | **1.002** |
> | Antipadrão A2: worker em SP chamando APIs dos EUA em série | 365 (3 saltos) | 99 | 460 | 110 | **1.034** (▲ +235 ms desperdiçados) |
>
> *\* Segmento não rotulado no gráfico (diferença até o total).*
>
> **Painel 2: custo mensal por camada (R$).** Camadas: STT (Flux + AssemblyAI), LLMs (OpenRouter), TTS (ElevenLabs/Cartesia), Azure CAPT, Speechace Premium, infra (LiveKit + VPS).
>
> | Cenário | Total/mês | R$/h | Parcelas legíveis no gráfico |
> | :-- | --: | --: | :-- |
> | Cascata Elite (20 h/mês) | R$ 454,01 | 22,70 | Infra R$ 139 |
> | Cascata Elite (40 h/mês) | R$ 804,98 | 20,12 | LLMs R$ 221 · TTS R$ 257 · infra R$ 139 |
> | Cascata Ultra (20 h/mês) | R$ 1.150,26 | 57,51 | Speechace R$ 696 · infra R$ 139 |
> | Cascata Ultra (40 h/mês) | R$ 1.501,23 | 37,53 | LLMs R$ 221 · TTS R$ 257 · Speechace R$ 696 · infra R$ 139 |
> | Referência: só gpt-realtime-2.1 (áudio puro, sem CAPT nem FSRS) | R$ 320,83 (US$ 57,60) em 20 h · R$ 641,66 (US$ 115,20) em 40 h | — | — |
>
> **Leitura:**
> - A latência é estimada a partir de SP, com cabo submarino SP↔Ashburn de ~115 ms RTT.
> - Manter o *Agent Worker* em us-east, acoplado ao WebRTC do LiveKit em SP, elimina dois saltos transcontinentais (~235 ms).
> - Câmbio de nov/2026: US$ 1 = R$ 5,57, sem IOF.
> - Mesmo o stack Ultra custa menos da metade de aulas equivalentes com professores certificados.
>
> *Fontes do gráfico:* OpenAI API Pricing, OpenRouter (Gemini 3.1 Flash Lite, Claude Sonnet 4.6, Claude Fable 5.2), Coval (STT Benchmarks 2026), Micdrop, CodeSOTA, TonePerfect (Azure CAPT) e TonePerfect (preços de CAPT).

Dois ajustes finos acompanham essa modelagem estimada. Na **latência**, não existe um benchmark independente público medindo simultaneamente todas essas pilhas a partir de São Paulo — os valores combinam estimativa física de trânsito submarino (\~130 ms ida e volta na topologia ótima) com medianas publicadas de cada API33, devendo ser validados com telemetria real (ex.: voicegateway71) logo na Fase 2\. Na prática diária, você alterna conforme o objetivo: **Modo Cascata** (749–1.002 ms estimados) para diálogos analíticos e correção sintática precisa via OpenRouter, e **Modo Full-Duplex (gpt-realtime-2.1)** (\~440 ms estimados — abaixo do limiar de 500 ms da conversa natural1) para rodadas 4/3/2 sob pressão de tempo33. No **orçamento**, a modelagem usou a tarifa de US\$ 0,0065/min para o Deepgram Flux; aplicando a tarifa de tabela Pay As You Go pós-promoção de novembro de 2026 (US\$ 0,0077/min56), o acréscimo é marginal (+US\$ 0,94/mês em 20h, ou \+US\$ 1,87/mês em 40h). Mesmo na configuração máxima **Cascata Ultra** (com Speechace Premium fixo de US\$ 125/mês), o custo cai de R\$ 57,51/h (20h/mês) para **R\$ 37,53/h** em 40h/mês — uma fração do valor de 40 horas com professores certificados CELTA/DELTA (R\$ 120–220/h no italki)1.

### K2 · 3. O Coração Pedagógico: Ciclo Fechado de Cards Falados, Retreinamento e Grafo de Erros

Flashcards tradicionais falham em desenvolver fluência falada porque treinam **memória declarativa de reconhecimento** (ver uma frase escrita e pensar *"eu sei o que significa"*), enquanto a conversação em tempo real exige **recuperação procedimental motora** sob pressão de tempo1. Para atender integralmente ao requisito de **cards que fazem treinar de novo as mesmas frases com ajuste contínuo da evolução**, o sistema substitui o SM-2 do FreeLingo por um **Motor de Ciclo Fechado com FSRS-6/7 e Grafo de Erros (pgvector)**.  

> 📊 **Gráfico K2-3 (transcrição) — Ciclo fechado de retreinamento.**
>
> 1. **Conversa real:** prompt anti-bajulação e autorreparo.
> 2. **Auditoria paralela:** ASR literal + CAPT fonético e prosódia.
> 3. **Geração de card falado:** 3 registros + áudio nativo + IPA.
> 4. **Retreinamento oral:** falar sem texto + *micro-takes* 0,75x → 1,15x.
> 5. **Nota objetiva FSRS:** mapeamento acústico → Again/Hard/Good/Easy.
> 6. **Reinjeção espontânea:** frases vencidas no próximo role-play.
>
> Depois do passo 6, o ciclo volta ao 1. No centro fica o **Grafo de Erros PB→EN + Motor FSRS-6/7**, que troca dados (setas tracejadas) com os passos 3, 4 e 5.

#### K2 · 3.1. Modelagem de Dados e Grafo de Erros (PostgreSQL 16 + pgvector)

Aproveitando o PostgreSQL 16 já presente no artcc/freelingo2, instala-se a extensão **pgvector** (com índice HNSW e hnsw.iterative\_scan \= relaxed\_order para impedir truncamento em buscas filtradas por usuário ou taxonomia72) e cinco novas tabelas via migração Alembic:

| Tabela (PostgreSQL 16\) | Campos-Chave | Função no Motor Evolutivo |
| :---- | :---- | :---- |
| **utterances** | id, session\_id, audio\_s3\_uri, transcript\_stream, transcript\_verbatim, filler\_count, wpm, articulation\_rate, mean\_length\_run, azure\_capt\_json, speechace\_json, created\_at | Guarda a evidência bruta de cada turno (áudio \+ transcrição literal AssemblyAI-3.7 \+ JSON acústico) sem apagar erros nem hesitações12. |
| **error\_nodes** | id, user\_id, taxonomy (pb\_epenthesis, pb\_palatalization, vowel\_collapse, stress\_timing, pro\_drop\_syntax, passive\_overlap, collocation\_gap, pragmatic\_hedging), pattern\_key, recurrence\_count, ewma\_mastery, embedding vector(1536), last\_seen\_at | **Grafo de Erros PB→EN:** consolida padrões recorrentes e permite busca híbrida (semântica \+ textual) dos pontos mais fracos antes de cada sessão1. |
| **spoken\_cards** | id, error\_node\_id, prompt\_cue, target\_sentence, register\_casual, register\_native, register\_formal, target\_ipa, reference\_audio\_url, pb\_trap\_tip, fsrs\_state\_json, due\_at, desired\_retention, anki\_note\_id | Cada card é uma frase completa com pista situacional, 3 registros (*SpeaKoach*), IPA alvo, áudio nativo e estado FSRS serializado6. |
| **spoken\_review\_logs** | id, card\_id, rating (1..4), mode (active\_drill, shadowing\_take, spontaneous\_live), pron\_score, prosody\_score, fluency\_score, recall\_latency\_ms, heard\_ipa, review\_datetime\_utc | Histórico *append-only* estritamente em UTC exigido pelo **fsrs-optimizer** para treinar seus 21 pesos individuais10. |
| **cefr\_snapshots** | id, user\_id, week\_start, cefr\_pron, cefr\_fluency, cefr\_grammar, cefr\_vocab, cefr\_coherence, pb\_interference\_index, filler\_rate\_per\_100w, fusion\_audit\_md | Série histórica objetiva de evolução, separando progresso real de sensação subjetiva de fluência1. |

#### K2 · 3.2. Rubrica Objetiva de Retreinamento das Mesmas Frases no FSRS-6/7

No benchmark público mantido pelos criadores do FSRS sobre **9.999 coleções do Anki** (349,9 milhões de revisões avaliadas de um conjunto inicial de 727 milhões), o **FSRS-6** superou o SM-2 em **99,6%** das coleções (e o FSRS-5 em 88,2%), com redução estimada pelos desenvolvedores de **20% a 30%** no volume de revisões para a mesma retenção1. Na stack Python, o py-fsrs entrega o escalonador FSRS-6 (21 pesos \+ otimizador)10; já na rota alternativa TypeScript/Rust, o ts-fsrs v6 e o fsrs-rs já incorporam o **FSRS-7** com otimização conjunta e intervalos fracionários23.  
Para impedir o autoengano nas revisões, o sistema exibe **apenas o gatilho situacional** (por exemplo: *"Recuse o prazo do cliente sem parecer evasivo, usando 'push back on' \+ sujeito explícito"*) e abre o microfone sem mostrar a frase em inglês. O áudio gravado é avaliado pelo **Azure ReferenceText \+ Prosódia** ou **Speechace score/text** e mapeado automaticamente para a nota FSRS (com opção de ajuste manual em caso de ruído ambiente):

| Nota FSRS-6/7 | Critério Objetivo Combinado (Semântica \+ CAPT \+ Latência) | Fluxo Imediato de Retreinamento |
| :---- | :---- | :---- |
| **1 — Again** (Lapso / Travamento) | Omissão/desvio na estrutura-alvo, **ou** AccuracyScore \< 65, **ou** ProsodyScore \< 60, **ou** demora \>6 s para iniciar a fala34. | Abre automaticamente o **Estúdio de *Takes***: reproduz o áudio nativo em 0,75x (Cartesia), destaca fonemas com erro em vermelho/âmbar exibindo IPA esperado vs. ouvido e solicita 2 a 5 repetições progressivas (0,75x → 1,0x) até atingir nota ≥80 — respeitando o limite empírico de **5–8 repetições por trecho** (Hamada/Shiki) para evitar fadiga1. |
| **2 — Hard** (Recuperação Custosa) | Estrutura correta, mas AccuracyScore entre **65 e 79**, **ou** pausa longa no meio da cláusula / 2+ *fillers* (*um/uh*), **ou** início em 3,5–6 s12. | Mostra dica articulatória direcionada (ex.: evitar epêntese \[i\] e palatalização em codas finais), oferece 1 *take* opcional de polimento e aplica intervalo curto de reaprendizagem (relearning\_steps)1. |
| **3 — Good** (Domínio Funcional) | Estrutura intacta, AccuracyScore ≥ 80, ProsodyScore ≥ 75, sem interferência crítica PB→EN e início em 1,5–3,5 s34. | Agenda pelo intervalo padrão do FSRS (desired\_retention \= 0,90, enable\_fuzzing \= True) e libera o card para **reinjeção espontânea**10. |
| **4 — Easy** (Automaticidade) | Produção fluida em \<1,5 s com AccuracyScore ≥ 90, ProsodyScore ≥ 85, sem pausas anômalas nem *fillers* — ou **uso correto detectado espontaneamente em role-play ao vivo**34. | Amplia rapidamente a Estabilidade (S) no FSRS e reduz o peso de prioridade do nó no error\_nodes75. |

#### K2 · 3.3. Reinjeção Espontânea e Ajuste Evolutivo Contínuo

A transferência real dos cards para a conversação livre ocorre por meio de três engrenagens complementares. Na **reinjeção oculta**, antes de cada sessão ao vivo, o backend consulta 3 a 5 spoken\_cards vencidos ou com maior taxa de lapso no error\_nodes e os anexa ao bloco dinâmico final do contexto do tutor (*"Conduza a reunião de modo que o usuário precise justificar um corte de escopo usando concessão polida; não cite as frases-alvo"*). Quando a transcrição literal \+ CAPT confirma que você empregou a estrutura corretamente durante o diálogo livre, o backend grava uma revisão spontaneous\_live no spoken\_review\_logs1.  
Em paralelo, a máquina de estados **Pipecat Flows** conduz sessões do **protocolo 4/3/2 modificado** (exposição de um tema familiar em 4 min, 3 min e 2 min com tópicos intercalados, inserindo no máximo 2 ou 3 correções ou blocos formulaicos entre a primeira e a segunda entrega — variação respaldada por Tran & Saito, 2021\)1, enquanto *mastery gates* inspirados no **Sotto** impedem o avanço de nível CEFR antes de demonstração prática consistente5. Por fim, o sistema monitora os **seis gargalos estruturais de brasileiros no inglês** — epêntese vocálica \[i\], palatalização de /t, d/, colapso de vogais tensa/frouxa (/i–ɪ, ɛ–æ, u–ʊ/), ritmo silábico/redução de schwa, sujeito/objeto nulo e passiva (*pro-drop*), e *hedging* corporativo1 — e aciona o **fsrs-optimizer** a partir de **512 a 1.000 revisões inter-dias** (mantendo os 21 novos pesos apenas quando superam o *log-loss* atual, critério usado em apps FSRS de produção como flangu, e reotimizando a cada \+20% de novas revisões)1.

### K2 · 4. Roadmap Completo de Implementação: Do Projeto Pronto ao Sistema Integrado (12 Semanas)

O plano a seguir foi desenhado para entregar **valor praticável já no Dia 2**, evoluindo o *fork* do artcc/freelingo em seis etapas modulares até consolidar o sistema completo.  

> 📊 **Gráfico K2-4 (transcrição) — "Roadmap de 12 semanas: do fork operacional no Dia 2 ao sistema definitivo".**
> Linha do tempo vertical com seis fases. Cada fase tem objetivo, entregas, tags de componentes e um "Definition of Done". O conteúdo é o mesmo das Fases 0–5 do texto da seção 4 de K2.
>
> Rótulos lidos na imagem original, que tem baixa resolução:
> - **Fase 0 (Dias 1–3):** fork operacional do FreeLingo em produção.
> - **Fase 1 (Semanas 1–2):** roteamento BYOK Dual-Key (OpenRouter + OpenAI) e memória persistente.
> - **Fase 2 (Semanas 3–4):** motor de voz de ultra-baixa latência com Pipecat e ASR verbatim.
> - **Fase 3 (Semanas 5–6):** auditoria fonética paralela e prosódia (rótulo parcialmente ilegível).
> - **Fase 4 (Semanas 7–9):** retreino falado em ciclo fechado com py-FSRS e busca semântica.
> - **Fase 5 (Semanas 10–12):** mineração com asbplayer, sync com Anki *headless* e calibração CEFR.
>
> A Parte I reorganiza essas fases nas Ondas 0–9 (§5.3).

#### K2 · Fase 0 (Dias 1–3) — Ignição Imediata sobre Base Pronta e Validação de UX

Nos três primeiros dias, o foco é colocar sua instância pessoal no ar e validar o fluxo de fonética do principal repositório doador antes de começar as integrações de código.

> 1. **Subir o artcc/freelingo em Docker Compose:** Clone o repositório, configure .env (POSTGRES\_\*, REDIS\_PASSWORD, SECRET\_KEY, chaves OpenAI) e aplique vm.overcommit\_memory=1 no host Linux para evitar falhas de snapshot RDB do Redis 72. Exponha a aplicação atrás de proxy reverso (Caddy ou Nginx) com **HTTPS obrigatório** (navegadores exigem contexto seguro para liberar o microfone) e encaminhe /ws/\* (incluindo /ws/conversation) diretamente para backend:8000, já que rewrites HTTP do Next.js não fazem upgrade de WebSocket2.  
> 2. **Garantir higiene de modelos OpenAI:** Use a branch mais recente do FreeLingo com áudio migrado para Realtime TTS e gpt-transcribe, removendo qualquer referência legada a gpt-4o-mini-tts ou whisper-1 antes do desligamento de janeiro/fevereiro de 20272.  
> 3. **Subir o wzsyyh/SpeaKoach como sandbox paralelo (docker compose up \-d):** Conecte sua chave do OpenRouter na tela *Settings* e execute três sessões de teste para avaliar o sublinhado fonético inline, o comparador de IPA esperado vs. ouvido, a regravação em *takes* e as três reescritas de registro (*casual / native / formal*)6.  
> 4. **Critério de validação (*Definition of Done*):** FreeLingo operando em HTTPS com microfone validado, teste de nivelamento CEFR concluído e primeira conversa persistida no PostgreSQL 162.

#### K2 · Fase 1 (Semanas 1–2) — Roteador Dual-Key (OpenRouter + OpenAI) e Anti-Bajulação

Com a base ativa, você adiciona suporte de primeira classe ao OpenRouter mantendo a chave direta da OpenAI em paralelo, e substitui o comportamento complacente padrão por engenharia pedagógica anti-bajulação.

> 1. **Implementar o adaptador OpenRouterClient no backend FastAPI:** Como todas as chamadas de IA no FreeLingo são centralizadas no backend (mantendo credenciais fora do navegador)2, crie um cliente compatível apontando para https\://openrouter.ai/api/v177 com três perfis selecionáveis na UI: voice\_fast (google/gemini-3.1-flash-lite Priority ou anthropic/claude-haiku-5.5), voice\_nuance (anthropic/claude-sonnet-4.6 com session\_id sticky e preferred\_max\_latency: {"p90": 1.2}) e diagnostic\_frontier (anthropic/claude-fable-5.2 ou openai/gpt-6.2-astra com response\_format: json\_schema e provider.require\_parameters: true)29.  
> 2. **Preservar o provedor nativo OpenAI lado a lado:** Mantenha a integração direta com a OpenAI (Responses API para gpt-6.2-sol / gpt-6.2-astra e WebSocket /realtime para gpt-realtime-2.1) com um seletor de motor na tela de sessão2.  
> 3. **Instalar prompts anti-bajulação e autorreparo:** Reescreva as instruções do tutor Capi aplicando os achados de Lyster & Saito e o guia de prompting em tempo real1: personas com fricção realista (diretor cético, cliente ocupado, entrevistador técnico), limite de 2–3 frases por turno, proibição de *recasts* silenciosos e elogios genéricos, obrigatoriedade de **prompts de autorreparo** restritos a **no máximo 1 erro crítico por turno** (regra do *Local AI English Tutor*) e proibição expressa de o LLM inventar notas ou comentários fonéticos sem receber evidência do bloco \[ACOUSTIC\_EVIDENCE\]1.  
> 4. **Transplantar ferramentas agênticas do OpenLingo:** Adicione chamadas de ferramenta tipadas (readMemory, addMemory, rewriteAllMemory, createUnit, readArticle) para que o tutor gerencie contexto persistente e monte aulas instantâneas a partir de artigos reais da sua área profissional3.  
> 5. **Critério de validação (*Definition of Done*):** Alternância OpenRouter↔OpenAI sem reiniciar serviços e taxa de *cache hit* ≥75% nas sessões de 15+ turnos no painel do OpenRouter29.

#### K2 · Fase 2 (Semanas 3–4) — Motor de Voz de Elite (LiveKit + Pipecat) e Escuta Verbatim

Esta etapa eleva a fluidez da chamada ao nível de sistemas comerciais de ponta e inaugura a captura literal dos erros.

> 1. **Implantar o microserviço voice-engine (Python \+ Pipecat \+ LiveKitTransport) em us-east (Ashburn):** Conecte o cliente Next.js ao LiveKit Cloud (borda WebRTC automática em São Paulo) despachando *jobs* para o *Worker* em Ashburn, minimizando saltos transcontinentais9.  
> 2. **Ativar ambos os modos de conversação em tempo real:** No **Modo A (Cascata via Pipecat)**, conecte LiveKitInput → Smart Turn v3.2 / Deepgram Flux (com opção de AssemblyAI Universal 3.6 Pro ou ElevenLabs Scribe v3 Live) → OpenRouterLLM → Cartesia Sonic 3.6 (ou ElevenLabs v4 Turbo) → LiveKitOutput, protegendo o stream do Deepgram com VAD local para não pagar por silêncio morto8. No **Modo B (Full-Duplex via OpenAI Direta)**, abra RealtimeSession em WebRTC sobre gpt-realtime-2.1 com turn\_detection: {"type": "semantic\_vad", "eagerness": "auto"}, input\_audio\_transcription ativo e chamadas *out-of-band* (conversation: "none") para registrar telemetria sem contaminar o histórico32.  
> 3. **Bifurcar o áudio bruto para auditoria literal (ParallelPipeline):** Salve cada turno falado do usuário em WAV/PCM no storage (R2/S3/MinIO) e envie-o assincronamente ao **AssemblyAI-STT-3.7** (disfluencies: true, format\_text: false)8. Passe a exibir na tela a transcrição literal sem higienização — preservando *um/uh*, repetições e falsos inícios — e calcule a taxa de muletas por 100 palavras4.  
> 4. **Critério de validação (*Definition of Done*):** Telemetria de latência ponta-a-ponta confirmando \<800 ms no Modo Cascata Rápida e \<500 ms no Modo OpenAI Realtime33, *barge-in* sem cortes durante pausas de raciocínio e persistência integral dos turnos na tabela utterances.

#### K2 · Fase 3 (Semanas 5–6) — Ramo Paralelo de CAPT Acústico e Estúdio de *Takes*

Com a Trilha 2 capturando o áudio bruto, acoplam-se os motores fonéticos objetivos e a interface de polimento oral.

> 1. **Conectar o Azure AI Speech SDK (brazilsouth) em paralelo:** Configure PronunciationAssessmentConfig com Granularity.Phoneme, PhonemeAlphabet.IPA, EnableProsodyAssessment() e EnableMiscue \= True34. Para turnos espontâneos, utilize avaliação *unscripted* ou passe a transcrição literal validada da Trilha 2 como ReferenceText para alinhamento fonêmico mais preciso34.  
> 2. **Conectar o Speechace API v9 (score/speech e score/text):** Ao encerrar cada sessão (e em respostas espontâneas acima de 20 segundos), envie o áudio ao score/speech para coletar articulation\_rate, mean\_length\_run, all\_pause\_list, sub-scores de gramática/vocabulário/coerência e a banda **cefr\_score (A0–C2)**13.  
> 3. **Transplantar o Estúdio de *Takes* do wzsyyh/SpeaKoach no frontend Next.js:** Renderize cada frase auditada com sublinhado âmbar (notas 70–79) e destaque vermelho (\<70), *tooltip* exibindo IPA esperado vs. IPA ouvido (NBestPhonemes / sound\_most\_like) acompanhado de dica articulatória para interferências do português brasileiro, seletor de **3 Registros (*Casual / Native / Formal*)** e botão **Gravar Novo *Take*** com áudio-guia do Cartesia em velocidade ajustável (0,75x, 1,0x, 1,15x)1. Mantenha opcionalmente o pipeline Python local do SpeaKoach (wav2vec2 \+ CTC \+ GOP) para drills offline6.  
> 4. **Critério de validação (*Definition of Done*):** Relatório acústico salvo em JSON por turno no PostgreSQL e reavaliação de novos *takes* concluída em menos de 2 segundos.

#### K2 · Fase 4 (Semanas 7–9) — Motor FSRS-6/7, Ciclo Fechado de Cards Falados e Grafo de Erros

Esta é a etapa que unifica conversação, cards e evolução em um único circuito autoadaptativo.

> 1. **Substituir o SM-2 do FreeLingo por py-fsrs (FSRS-6) \+ pgvector:** Execute as migrações Alembic para criar error\_nodes, spoken\_cards e spoken\_review\_logs, inicializando o Scheduler com desired\_retention \= 0.90, learning\_steps \= (1m, 10m), relearning\_steps \= (10m,), enable\_fuzzing \= True e timestamps estritamente em UTC10.  
> 2. **Construir o Sintetizador Pós-Sessão (claude-fable-5.2 / gpt-6.2-astra via OpenRouter):** Ao fim da conversa, um worker reúne a transcrição verbatim, o JSON acústico Azure/Speechace e os 10 padrões similares mais próximos no error\_nodes (busca híbrida pgvector HNSW \+ FTS)11. O modelo gera em JSON Schema estrito: os 3 padrões sintático-fonéticos prioritários, 3 colocações idiomáticas perdidas (com variantes *casual/native/formal*), 1 observação pragmática de tom/*hedging* e 3 a 6 novos spoken\_cards já sintetizados em áudio nativo (Cartesia/ElevenLabs)1.  
> 3. **Lançar a Fila Diária de Retreinamento Oral e a Reinjeção Espontânea:** Na revisão de cards, oculte o texto em inglês até a gravação da resposta falada, aplique a rubrica CAPT → FSRS (Again/Hard/Good/Easy) e abra o Estúdio de *Takes* automaticamente em qualquer Again ou Hard. Antes de cada nova conversa ao vivo, anexe 3 a 5 cards vencidos ao final do contexto (sem quebrar o KV cache do prefixo\!) e registre automaticamente revisões spontaneous\_live quando forem produzidos com sucesso em fala espontânea54.  
> 4. **Adicionar Modo 4/3/2 Modificado e Menu *Drills*:** Modele o protocolo **4 min → feedback de 2–3 travas → 3 min → 2 min** em **Pipecat Flows** (com tópicos intercalados) e crie um espaço dedicado para *shadowing* e pares mínimos (*ship/sheep*, *bat/bet*, *boot/foot*) que **não contabiliza falhas** no placar global de erros (padrão do *Local AI English Tutor*)1.  
> 5. **Critério de validação (*Definition of Done*):** Erro cometido em conversa gera card automático com áudio; revisão oral pontua objetivamente no FSRS-6; frase vencida retorna organicamente no diálogo seguinte e avança no agendador ao ser produzida sem apoio.

#### K2 · Fase 5 (Semanas 10–12) — Auto-Otimização FSRS, Ponte asbplayer/Anki e Fechamento C1–C2

Na reta final, o sistema passa a se recalibrar estatisticamente, se conecta à sua imersão em vídeo e prepara sua exposição a interlocutores humanos.

> 1. **Ativar o otimizador pessoal fsrs\[optimizer\]:** Programe um job semanal sobre spoken\_review\_logs que, ao ultrapassar **512 revisões inter-dias** (e a cada \+20% de novas revisões), recalcula seus 21 parâmetros individuais via Optimizer(review\_logs).compute\_optimal\_parameters() e só promove os novos pesos se houver redução comprovada do *log-loss* preditivo10.  
> 2. **Estabelecer a ponte bidirecional Anki \+ asbplayer:** Implante o **glechic/anki-connect-server** (ou conecte ao plugin AnkiConnect local na porta 8765\)22. Cards criados pelo tutor são espelhados para revisão móvel no Anki via addNote \+ storeMediaFile (em MP3 para compatibilidade com iOS/AnkiWeb)80, enquanto frases autênticas mineradas no Netflix/YouTube pelo **asbplayer** (Ctrl+Shift+X) entram no banco via findNotes \+ notesInfo para serem reinjetadas nas suas conversas ao vivo21.  
> 3. **Criar Episódio Diário em Áudio e Painel de Evolução CEFR:** Gere toda manhã (padrão **Sotto**) um briefing de áudio de 5 minutos baseado nas suas notas de trabalho costurando seus 10 cards vencidos do dia5. Exiba no painel (inspirado no *Confidence Trend* do **EchoWise**16) a curva semanal de WPM, *mean length of run*, queda de *fillers*/100 palavras, índice das seis interferências PB→EN e sub-scores CEFR A0–C2 do Speechace1, complementada por uma auditoria mensal multimodelo via **OpenRouter Fusion**37.  
> 4. **Implementar o "Dossiê para Tutor Humano":** Exporte em um clique um resumo em Markdown/PDF com seus cinco erros fósseis mais persistentes e três trechos de áudio reais para orientar sua sessão semanal de 1 hora com professor certificado CELTA/DELTA (italki), além de roteiros para discursos no **Toastmasters** e rodadas de 7 minutos no **Episoden**1.  
> 5. **Critério de validação (*Definition of Done*):** Rotina diária equilibrada nos quatro pilares de Paul Nation — 25% input autêntico (asbplayer \+ episódios), 25% produção comunicativa, 25% estudo deliberado (CAPT \+ FSRS-6/7) e 25% fluência 4/3/2 sob pressão com validação humana semanal1.

### K2 · 5. Rota Alternativa (Licença MIT) e Checklist de Armadilhas de Produção

#### K2 · Quando Adotar a Rota Alternativa (pretzelai/openlingo + Sidecar Python)

Caso a preservação de licença permissiva **MIT** para futura exploração comercial proprietária seja prioridade desde o início, basta trocar a camada web mantendo intactas todas as trilhas e fases do roadmap: faça *fork* do **pretzelai/openlingo** (Next.js 16 \+ Bun \+ PostgreSQL 16 \+ Drizzle ORM \+ Vercel AI SDK 6\)3, substitua imediatamente gpt-4o-mini-tts e whisper (deprecados em jan–fev/2027)17, adicione o pacote oficial @openrouter/ai-sdk-provider19, troque o SM-2 pelo **ts-fsrs v6** com suporte nativo ao **FSRS-7** e otimizador Rust/WASM **@open-spaced-repetition/binding**23, e conecte um único microserviço Python (MIT/Apache 2.0) abrigando Pipecat \+ LiveKit \+ Azure/Speechace \+ biblioteca MIT do SpeaKoach sobre o mesmo banco PostgreSQL3.

#### K2 · Seis Armadilhas Técnicas Críticas de 2026–2027 a Evitar

Antes de levar o sistema a uso contínuo, verifique sistematicamente os seis pontos abaixo para evitar retrabalho e custos ou latências ocultas:

> 1. **Desligamento confirmado de modelos de áudio legados da OpenAI:** Não dependa de tts-1, tts-1-hd ou gpt-4o-mini-tts (desligamento em **6 de janeiro de 2027**), nem de whisper-1, gpt-4o-transcribe, gpt-4o-mini-transcribe ou gpt-4o-transcribe-diarize (desligamento em **26 de fevereiro de 2027**)17. Adote gpt-transcribe, gpt-live-transcribe, gpt-realtime-2.1 ou APIs especializadas (Deepgram Flux, AssemblyAI-STT-3.7, Cartesia Sonic 3.6, ElevenLabs v4 Turbo)17.  
> 2. **Restrições dos endpoints de áudio do OpenRouter:** Segundo testes reportados por desenvolvedores em novembro de 2026 e a documentação oficial, /api/v1/audio/speech no OpenRouter rejeita wav com erro 400 (aceitando pcm e mp3), diversos modelos em /api/v1/audio/transcriptions retornam 400 ao receber keyterms, e /api/v1/responses não aceita o parâmetro audio de saída (que exige /api/v1/chat/completions com stream: true e format: "pcm16")14. Concentre o OpenRouter onde ele entrega vantagem máxima — roteamento de LLMs de texto/raciocínio, Structured Outputs e Fusion — e conecte STT, TTS e Realtime diretamente aos provedores especializados14.  
> 3. **Cobrança por silêncio morto em WebSockets STT:** O Deepgram contabiliza todo segundo de áudio transmitido enquanto o socket permanece recebendo frames, incluindo silêncio antes do fim de turno55. Filtre o microfone com VAD local/Pipecat antes de transmitir pausas ociosas27.  
> 4. **Restrições de prosódia no Azure e de timestamps no gpt-live-transcribe:** A nota de prosódia do Azure existe **exclusivamente em en-US e exclusivamente via Speech SDK** (a API REST não oferece suporte)34; além disso, o gpt-live-transcribe da OpenAI **não retorna timestamps de palavra nem diarização**57, motivo pelo qual a geração de cards e análise de pausas deve sempre apoiar-se no AssemblyAI-STT-3.7, Azure SDK ou Speechace12.  
> 5. **Invalidação acidental do KV Cache no OpenRouter:** Inserir timestamps, contadores de turno ou a lista diária de cards vencidos no topo do system prompt destrói o prefixo em cache a cada rodada, elevando latência e custo54. Mantenha o cabeçalho pedagógico imutável e anexe qualquer estado volátil apenas ao final do prompt54.  
> 6. **Limites da prática exclusivamente com IA:** Mesmo o sistema BYOK mais sofisticado mantém a ansiedade de fala perto de zero (em estudo de 2026 com 48 universitários, a ansiedade prejudicou o desempenho com humanos em r \= \-0,500, mas praticamente zerou diante de IA em r \= \-0,042)1. Trate sua plataforma como o laboratório diário de alto volume, precisão acústica e automaticidade via FSRS-6/7 — e valide semanalmente o ganho sob fricção humana imprevisível para consolidar o salto definitivo aos níveis C1 e C21.

##### K2 · Referências citadas

> 1. Relatório K1, reproduzido na íntegra nesta Parte III (documento de origem incorporado ao ROADMAP).  
> 2. GitHub \- artcc/freelingo: Open-source, self-hosted AI language, [https\://github.com/ArtCC/freelingo](https://github.com/ArtCC/freelingo)  
> 3. [https\://github.com/pretzelai/openlingo](https://github.com/pretzelai/openlingo)  
> 4. [https\://github.com/mauroturner/local-ai-english-tutor](https://github.com/mauroturner/local-ai-english-tutor)  
> 5. GitHub \- affromero/Sotto: Self-hosted, open source AI language, [https\://github.com/affromero/Sotto](https://github.com/affromero/Sotto)  
> 6. [https\://github.com/wzsyyh/SpeaKoach](https://github.com/wzsyyh/SpeaKoach)  
> 7. Azure Pronunciation Assessment Alternative: REST, \$10/month, [https\://api.toneperfect.app/compare/azure-pronunciation-assessment/](https://api.toneperfect.app/compare/azure-pronunciation-assessment/)  
> 8. pipecat-ai/pipecat: Open Source framework for voice agents, [https\://github.com/pipecat-ai/pipecat](https://github.com/pipecat-ai/pipecat)  
> 9. Regions, regional endpoints, and static IPs \- LiveKit Documentation, [https\://docs.livekit.io/deploy/admin/regions/endpoints/](https://docs.livekit.io/deploy/admin/regions/endpoints/)  
> 10. GitHub \- open-spaced-repetition/py-fsrs: Python Package for FSRS, [https\://github.com/open-spaced-repetition/py-fsrs](https://github.com/open-spaced-repetition/py-fsrs)  
> 11. Design: PostgreSQL-native P1 search \- GitHub, [https\://github.com/writeitai/remember-stack/blob/main/plan/designs/postgres\_p1\_search\_projection\_design.md](https://github.com/writeitai/remember-stack/blob/main/plan/designs/postgres_p1_search_projection_design.md)  
> 12. [https\://www\.assemblyai.com/blog/verbatim-transcription-api](https://www.assemblyai.com/blog/verbatim-transcription-api)  
> 13. [https\://api-docs.speechace.com/api-reference/score-speech](https://api-docs.speechace.com/api-reference/score-speech)  
> 14. [https\://openrouter.ai/docs/guides/overview/multimodal/audio](https://openrouter.ai/docs/guides/overview/multimodal/audio)  
> 15. [https\://developers.openai.com/api/docs/guides/realtime](https://developers.openai.com/api/docs/guides/realtime)  
> 16. [https\://github.com/hujiulin/EchoWise](https://github.com/hujiulin/EchoWise)  
> 17. Pricing \| OpenAI API, [https\://developers.openai.com/api/docs/pricing](https://developers.openai.com/api/docs/pricing)  
> 18. freelingo/specs/games.instructions.md at main \- GitHub, [https\://github.com/artcc/freelingo/blob/main/specs/games.instructions.md](https://github.com/artcc/freelingo/blob/main/specs/games.instructions.md)  
> 19. The OpenRouter provider for the Vercel AI SDK contains ... \- GitHub, [https\://github.com/OpenRouterTeam/ai-sdk-provider](https://github.com/OpenRouterTeam/ai-sdk-provider)  
> 20. [https\://github.com/speaktosi/ai-english-tutor](https://github.com/speaktosi/ai-english-tutor)  
> 21. Asbplayer \- GitHub, [https\://github.com/asbplayer/asbplayer](https://github.com/asbplayer/asbplayer)  
> 22. glechic/anki-connect-server: Headless AnkiConnect ... \- GitHub, [https\://github.com/glechic/anki-connect-server](https://github.com/glechic/anki-connect-server)  
> 23. ts-fsrs \- Type-safe spaced repetition for TypeScript, [https\://open-spaced-repetition.github.io/ts-fsrs/](https://open-spaced-repetition.github.io/ts-fsrs/)  
> 24. [https\://github.com/Halleck45/OpenPronounce](https://github.com/Halleck45/OpenPronounce)  
> 25. GitHub \- open-spaced-repetition/ts-fsrs: ts-fsrs is a versatile package, [https\://github.com/open-spaced-repetition/ts-fsrs](https://github.com/open-spaced-repetition/ts-fsrs)  
> 26. VAD vs endpointing vs turn detection \| Awesome Voice AI, [https\://awesome-voice-ai.com/learn/turn-detection](https://awesome-voice-ai.com/learn/turn-detection)  
> 27. LiveKit vs Pipecat (2026): Voice AI Architecture Compared, [https\://www\.autointerviewai.com/blog/livekit-vs-pipecat-voice-ai-framework-2026](https://www.autointerviewai.com/blog/livekit-vs-pipecat-voice-ai-framework-2026)  
> 28. Cartesia vs ElevenLabs for a Real-Time Voice Agent \- Micdrop, [https\://micdrop.dev/blog/cartesia-vs-elevenlabs](https://micdrop.dev/blog/cartesia-vs-elevenlabs)  
> 29. Claude Sonnet 4.6 \- API Pricing & Benchmarks \- OpenRouter, [https\://openrouter.ai/anthropic/claude-sonnet-4.6](https://openrouter.ai/anthropic/claude-sonnet-4.6)  
> 30. [https\://www\.coval.ai/blog/best-speech-to-text-providers-in-2026-independent-benchmarks-and-how-to-choose/](https://www.coval.ai/blog/best-speech-to-text-providers-in-2026-independent-benchmarks-and-how-to-choose/)  
> 31. Gemini 3.1 Flash Lite \- API Pricing & Providers \- OpenRouter, [https\://openrouter.ai/google/gemini-3.1-flash-lite](https://openrouter.ai/google/gemini-3.1-flash-lite)  
> 32. OpenAI Realtime API \- LiveKit Documentation, [https\://docs.livekit.io/agents/models/realtime/openai/](https://docs.livekit.io/agents/models/realtime/openai/)  
> 33. [unknown\_url](http://docs.google.com/unknown_url)  
> 34. Use pronunciation assessment \- Foundry Tools \| Microsoft Learn, [https\://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-pronunciation-assessment](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-pronunciation-assessment)  
> 35. Azure Speech in Foundry Tools pricing, [https\://azure.microsoft.com/en-us/pricing/details/speech/](https://azure.microsoft.com/en-us/pricing/details/speech/)  
> 36. Structured Outputs \- Type-Safe JSON Responses from AI Models, [https\://openrouter.ai/docs/guides/features/structured-outputs](https://openrouter.ai/docs/guides/features/structured-outputs)  
> 37. Discover models \| OpenRouter, [https\://openrouter.ai/discover](https://openrouter.ai/discover)  
> 38. Claude Fable 5.2 \- API Pricing & Benchmarks \- OpenRouter, [https\://openrouter.ai/anthropic/claude-fable-5.2](https://openrouter.ai/anthropic/claude-fable-5.2)  
> 39. GPT-6.2 Astra \- API Pricing & Benchmarks \- OpenRouter, [https\://openrouter.ai/openai/gpt-6.2-astra](https://openrouter.ai/openai/gpt-6.2-astra)  
> 40. LiveKit Agents vs Pipecat \- Meetrix, [https\://meetrix.io/blogs/livekit-agents-vs-pipecat/](https://meetrix.io/blogs/livekit-agents-vs-pipecat/)  
> 41. The best open source frameworks for building realtime voice and, [https\://livekit.com/blog/best-open-source-voice-and-video-ai-agent-frameworks](https://livekit.com/blog/best-open-source-voice-and-video-ai-agent-frameworks)  
> 42. LiveKit Agents vs Pipecat — Competitive Landscape, [https\://www\.livekit-academy.com/courses/competitive-landscape/livekit-vs-pipecat](https://www.livekit-academy.com/courses/competitive-landscape/livekit-vs-pipecat)  
> 43. XTurnix: Large-Scale Self-Supervised Turn Control through Two, [https\://www\.researchgate.net/publication/415267768\_XTurnix\_Large-Scale\_Self-Supervised\_Turn\_Control\_through\_Two-State\_Binary\_Decisions](https://www.researchgate.net/publication/415267768_XTurnix_Large-Scale_Self-Supervised_Turn_Control_through_Two-State_Binary_Decisions)  
> 44. Microsoft Azure Speech Services \- PixelsDesign, [https\://www\.pixelsdesign.it/docs/MicrosoftTTS\_Documentation.pdf](https://www.pixelsdesign.it/docs/MicrosoftTTS_Documentation.pdf)  
> 45. Azure Speech Service Overview \| PDF \- Scribd, [https\://www\.scribd.com/document/912689893/Azure-Ai-Services-Speech-Service](https://www.scribd.com/document/912689893/Azure-Ai-Services-Speech-Service)  
> 46. Prompt Caching \- Optimize AI Model Costs with Smart Caching, [https\://openrouter.ai/docs/guides/best-practices/prompt-caching](https://openrouter.ai/docs/guides/best-practices/prompt-caching)  
> 47. What STT/LLM/TTS combo are you running for production voice, [https\://www\.reddit.com/r/AI\_Agents/comments/1syuzg9/what\_sttllmtts\_combo\_are\_you\_running\_for/](https://www.reddit.com/r/AI_Agents/comments/1syuzg9/what_sttllmtts_combo_are_you_running_for/)  
> 48. OpenRouter Models Compared: 2026 Guide to Speed and Cost, [https\://dev.to/kuldeep\_paul/openrouter-models-compared-2026-guide-to-speed-and-cost-i0e](https://dev.to/kuldeep_paul/openrouter-models-compared-2026-guide-to-speed-and-cost-i0e)  
> 49. Claude Haiku 5.5 \- API Pricing & Benchmarks \- OpenRouter, [https\://openrouter.ai/anthropic/claude-haiku-5.5](https://openrouter.ai/anthropic/claude-haiku-5.5)  
> 50. Gemini 3.1 Flash Lite Preview \- API Pricing & Benchmarks, [https\://openrouter.ai/google/gemini-3.1-flash-lite-preview-20260303](https://openrouter.ai/google/gemini-3.1-flash-lite-preview-20260303)  
> 51. GPT-6.2 Sol \- API Pricing & Benchmarks \- OpenRouter, [https\://openrouter.ai/openai/gpt-6.2-sol](https://openrouter.ai/openai/gpt-6.2-sol)  
> 52. [https\://learn.microsoft.com/en-us/azure/foundry/openai/how-to/realtime-audio](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/realtime-audio)  
> 53. Claude Opus 5.5 \- API Pricing & Benchmarks \- OpenRouter, [https\://openrouter.ai/anthropic/claude-opus-5.5](https://openrouter.ai/anthropic/claude-opus-5.5)  
> 54. Latency and Performance \| Minimizing Gateway Latency \- OpenRouter, [https\://openrouter.ai/docs/guides/best-practices/latency-and-performance](https://openrouter.ai/docs/guides/best-practices/latency-and-performance)  
> 55. Deepgram Flux Review (2026): Nova-3 & Turn Detection Tested, [https\://www\.autointerviewai.com/blog/deepgram-flux-semantic-end-of-turn-stt-review-2026](https://www.autointerviewai.com/blog/deepgram-flux-semantic-end-of-turn-stt-review-2026)  
> 56. Deepgram pricing 2026: STT, TTS, and agent costs \| Cartesia, [https\://www\.cartesia.ai/learn/deepgram-pricing](https://www.cartesia.ai/learn/deepgram-pricing)  
> 57. [https\://aquavoice.com/blog/best-speech-to-text-api](https://aquavoice.com/blog/best-speech-to-text-api)  
> 58. Realtime \| ElevenLabs Documentation, [https\://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime](https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime)  
> 59. November 9, 2026 \| ElevenLabs Documentation, [https\://elevenlabs.io/docs/changelog/2026/11/9](https://elevenlabs.io/docs/changelog/2026/11/9)  
> 60. AssemblyAI-STT-3.7: for pre-recorded audio, with 32 languages and, [https\://www\.assemblyai.com/blog/assemblyai-stt-3-7-research](https://www.assemblyai.com/blog/assemblyai-stt-3-7-research)  
> 61. How to choose the best speech-to-text API for your product, [https\://www\.assemblyai.com/blog/how-to-choose-the-best-speech-to-text-api-for-your-product](https://www.assemblyai.com/blog/how-to-choose-the-best-speech-to-text-api-for-your-product)  
> 62. Formatting \| Speechmatics Docs, [https\://docs.speechmatics.com/speech-to-text/formatting](https://docs.speechmatics.com/speech-to-text/formatting)  
> 63. ElevenLabs vs Cartesia (2026): Voice Agent TTS Benchmark \- Cekura, [https\://www\.cekura.ai/blogs/elevenlabs-vs-cartesia](https://www.cekura.ai/blogs/elevenlabs-vs-cartesia)  
> 64. ElevenLabs vs OpenAI TTS vs Cartesia: Latency (2026), [https\://www\.aitoolsdigest.com/blog/elevenlabs-vs-openai-gpt-4o-mini-tts-vs-cartesia-latency-2026](https://www.aitoolsdigest.com/blog/elevenlabs-vs-openai-gpt-4o-mini-tts-vs-cartesia-latency-2026)  
> 65. Sonic AI voice: real-time TTS API with emotion \- Cartesia, [https\://www\.cartesia.ai/sonic](https://www.cartesia.ai/sonic)  
> 66. Text to speech with emotion: how to direct it \- Cartesia, [https\://www\.cartesia.ai/learn/text-to-speech-with-emotion](https://www.cartesia.ai/learn/text-to-speech-with-emotion)  
> 67. Issue \#2230 · Azure-Samples/cognitive-services-speech-sdk \- GitHub, [https\://github.com/Azure-Samples/cognitive-services-speech-sdk/issues/2230](https://github.com/Azure-Samples/cognitive-services-speech-sdk/issues/2230)  
> 68. SpeechSuper, Speechace & Azure Pronunciation API Pricing (Nov, [https\://api.toneperfect.app/blog/pronunciation-assessment-api-pricing-compared/](https://api.toneperfect.app/blog/pronunciation-assessment-api-pricing-compared/)  
> 69. Score Text \- Assess spoken language skills using speech recognition, [https\://api-docs.speechace.com/api-reference/score-text](https://api-docs.speechace.com/api-reference/score-text)  
> 70. SpeechSuper-API-Samples \- GitHub, [https\://github.com/speechsuper/SpeechSuper-API-Samples](https://github.com/speechsuper/SpeechSuper-API-Samples)  
> 71. Open-Source Voice AI Tools for LiveKit & Pipecat \| Mahimai, [https\://mahimai.ca/open-source](https://mahimai.ca/open-source)  
> 72. Best Database for AI Agents and How to Choose in 2027 \| Aerospike, [https\://aerospike.com/blog/best-database-ai-agents/](https://aerospike.com/blog/best-database-ai-agents/)  
> 73. GitHub \- open-spaced-repetition/fsrs-optimizer, [https\://github.com/open-spaced-repetition/fsrs-optimizer](https://github.com/open-spaced-repetition/fsrs-optimizer)  
> 74. Awesome FSRS \- open-spaced-repetition \- GitHub, [https\://github.com/open-spaced-repetition/awesome-fsrs](https://github.com/open-spaced-repetition/awesome-fsrs)  
> 75. The Algorithm · open-spaced-repetition/awesome-fsrs Wiki \- GitHub, [https\://github.com/open-spaced-repetition/awesome-fsrs/wiki/The-Algorithm](https://github.com/open-spaced-repetition/awesome-fsrs/wiki/The-Algorithm)  
> 76. Question/Suggestion · Issue \#347 · artcc/freelingo \- GitHub, [https\://github.com/artcc/freelingo/issues/347](https://github.com/artcc/freelingo/issues/347)  
> 77. Particle-1 (free) \- API Pricing & Providers \- OpenRouter, [https\://openrouter.ai/particle-ai/particle-1:free](https://openrouter.ai/particle-ai/particle-1:free)  
> 78. GPT Live Transcribe API Tutorial: Real-Time Captions \- DataCamp, [https\://www\.datacamp.com/tutorial/gpt-live-transcribe-api](https://www.datacamp.com/tutorial/gpt-live-transcribe-api)  
> 79. johan456789/anki-connect-mirror \- DeepWiki, [https\://deepwiki.com/johan456789/anki-connect-mirror](https://deepwiki.com/johan456789/anki-connect-mirror)  
> 80. AnkiConnect \- GitHub, [https\://github.com/amikey/anki-connect](https://github.com/amikey/anki-connect)  
> 81. asbplayer \- jp-mining-note \- GitHub Pages, [https\://arbyste.github.io/jp-mining-note-prerelease/setupasbplayer/](https://arbyste.github.io/jp-mining-note-prerelease/setupasbplayer/)  
> 82. OpenRouter as a first-class provider: read-aloud, model pickers, setup, [https\://github.com/y0sif/whisrs/issues/230](https://github.com/y0sif/whisrs/issues/230)  
> 83. [https\://openrouter.ai/docs/guides/overview/multimodal/stt](https://openrouter.ai/docs/guides/overview/multimodal/stt)
