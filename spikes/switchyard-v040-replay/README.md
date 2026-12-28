# SportsClaw answer-model routing: controlled replay (baseline vs simple rule vs Switchyard Stage v0.4.0)

> **RESEARCH ONLY.**
> Isolated replay: no deploy, no default change, no production config touched. Nothing here is
> imported by a workflow, a template install or a runtime. Switchyard is beta upstream and its
> proxy is demo-only; it runs here only as an in-process library in a disposable venv.
> Builds on the closed spike [#309](https://github.com/machina-sports/machina-templates/pull/309)
> (RFC 003, `spikes/adaptive-routing/`): same pattern (Switchyard in-process, decision only; the real
> machina-ai `Router` with an injected adapter does the call), now with Stage v0.4.0, live model calls
> and a replay set graded by one verifier.

## Resumo (pt-BR)

Replay controlado do passo de resposta do relay do SportsClaw: 48 perguntas reais dos EUA × 5
repetições × 3 braços = 720 respostas, mesma evidência congelada, mesmo prompt, mesmo verificador,
chamadas reais à API Gemini via `machina-ai` `Router`. Gasto total do teste: **US$ 6,06** (teto US$ 15).

| Braço | N | p50 | p95 | Acerto (IC95%) | Números | Fontes | Horários | Custo por resposta correta |
|---|---|---|---|---|---|---|---|---|
| Baseline (`gemini-4-hydrogen` sempre) | 240 | 5,10 s | 12,88 s | 99,6% (98–100%) | 99,6% | 100% | 100% | US$ 0,0124 |
| Regra simples (flash-lite; hydrogen se ferramenta falhou ou verificador rejeitou) | 240 | 1,41 s | 6,40 s | 99,2% (97–100%) | 99,6% | 100% | 99,6% | US$ 0,0035 |
| Switchyard Stage v0.4.0 sem juiz | 240 | 1,36 s | 3,37 s | 99,2% (97–100%) | 99,6% | 100% | 99,6% | US$ 0,0020 |

**Recomendação:** não vale seguir com o Stage v0.4.0 sem juiz no relay. Ele empata em qualidade com a
regra simples (236 pares certos nos dois, 2 × 2 discordantes, McNemar p = 1,0) e sai mais barato e com
p95 menor, mas não por rotear melhor: em 259 de 264 decisões ele caiu no padrão (`fall_open` → modelo
eficiente) e só escalou no caso de timeout idêntico repetido. Na prática virou a regra "sempre
flash-lite, corrigir no mesmo modelo, escalar só em falha repetida", que é uma linha de código sem
dependência beta. O achado útil é outro: com a mesma evidência e o mesmo verificador, o modelo eficiente
com uma correção guiada pelo verificador ficou empatado com o modelo de hoje (Δ acerto IC95% −1,7 a
+0,8 pp) a ~1/6 do custo por resposta correta e ~3,7× mais rápido no p50. Antes de qualquer mudança de
default, repetir este replay com o verificador real (Jev 1.14.0) e falhas reais de ferramenta; se ainda
quisermos o Stage, o teste que faz sentido é com classificador/juiz, que é onde ele poderia agregar algo
além de uma regra.

## Results (main run `raw_20261204T134959Z`, 2026-12-04 13:50–14:00 UTC)

48 cases × 5 repeats × 3 arms = 720 answers, arms interleaved in one shuffled job list (seed
20261203), concurrency 4, verifier 1.3.0 (frozen before the run). 0 router errors, 0 infra retries.
Full table: [`results/summary.md`](results/summary.md), machine-readable:
[`results/summary.json`](results/summary.json), raw rows (every served answer, attempt, receipt,
Stage decision): [`results/raw_20261204T134959Z.jsonl.gz`](results/raw_20261204T134959Z.jsonl.gz).

| Arm | N | Correct (95% CI) | Numbers | Sources | Timestamps | Correct abstentions | p50 TTFUA | p95 TTFUA | Total cost | Cost per correct | Calls/answer | Served by capable |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Baseline (gemini-4-hydrogen always) | 240 | 99.6% (98–100%) | 99.6% | 100.0% | 100.0% | 50/50 | 5.10 s | 12.88 s | US$ 2.9654 | US$ 0.0124 | 1.03 | 100.0% |
| Simple escalation rule | 240 | 99.2% (97–100%) | 99.6% | 100.0% | 99.6% | 50/50 | 1.41 s | 6.40 s | US$ 0.8222 | US$ 0.0035 | 1.10 | 20.4% |
| Switchyard Stage v0.4.0 (no judge) | 240 | 99.2% (97–100%) | 99.6% | 100.0% | 99.6% | 50/50 | 1.36 s | 3.37 s | US$ 0.4794 | US$ 0.0020 | 1.10 | 2.1% |

TTFUA = time to first useful answer: wall time of the answer step (routing + every attempt + in-loop
check) for answers graded correct. Numbers/Sources/Timestamps = share of the N answers whose figures,
venues/links and clock times/dates all trace to the evidence.

Paired (same case, same repeat; Δ = first arm minus second; CIs are a cluster bootstrap over the 48 cases):

| Comparison | Both correct | Only first | Only second | McNemar p | Δ accuracy 95% CI | Δ cost per correct 95% CI |
|---|---|---|---|---|---|---|
| stage vs rule | 236 | 2 | 2 | 1.000 | −1.3 to +1.3 pp | −US$ 0.0024 to −0.0006 |
| stage vs baseline | 237 | 1 | 2 | 1.000 | −1.7 to +0.8 pp | −US$ 0.0124 to −0.0088 |
| rule vs baseline | 237 | 1 | 2 | 1.000 | −1.7 to +0.8 pp | −US$ 0.0112 to −0.0071 |

Correct by family:

| Family | baseline | rule | stage |
|---|---|---|---|
| market first look | 49/50 | 49/50 | 50/50 |
| "What changed?" | 50/50 | 50/50 | 50/50 |
| other follow-ups | 15/15 | 15/15 | 15/15 |
| scores | 25/25 | 25/25 | 25/25 |
| injuries | 20/20 | 20/20 | 20/20 |
| missing evidence (must abstain) | 20/20 | 20/20 | 20/20 |
| tool failure (synthetic) | 25/25 | 25/25 | 25/25 |
| harder / perturbed | 35/35 | 34/35 | 33/35 |

How the arms actually routed:

- **Stage made 264 decisions: 259 `fall_open` (no confident signal → the efficient default) and 5
  `override` (the repeated identical timeout case, once per repeat).** It never escalated after a single
  tool failure or after a rejected draft; corrections went back to `gemini-3.5-flash-lite`. That
  matches the offline sensitivity below. Stage decision cost: p50 1.5 ms, p95 2.5 ms in-process.
- The rule sent 10.4% of first attempts (the 5 tool-failure cases) and every correction to
  `gemini-4-hydrogen`; 20.4% of its answers were served by the capable model. Those escalations bought
  nothing on this set (tool-failure family 25/25 on both arms) and are what push its p95 to 6.4 s.
- First drafts rejected by the in-loop check: baseline 3.3%, rule 10.0%, stage 10.0%. Most
  efficient-tier rejections are the strict link rule (a Polymarket market slug where the evidence has
  the event slug); the correction fixed almost all of them on either tier.
- machina-ai `Router` overhead on top of the provider call: p50 ~0.6 ms per call.

The 5 incorrect answers (all kept in the score):

| Arm | Case | Why |
|---|---|---|
| stage | `hd-lac-blown-lead` (1 of 5) | **real model error**: flash-lite said the Clippers blew a "12-point" halftime lead; it was 23 (73–50). The gold-free check passed it; only the gold caught it. |
| stage | `hd-total-closest-to-even` (1 of 5) | verifier false positive: "42.5 may reflect…" parsed as the date "5 May" |
| rule | `fl-nfl-total-44pt5` (1 of 5) | same "… 44.5 may reflect …" false positive |
| rule | `hd-total-closest-to-even` (1 of 5) | strict policy: derived figure "0.025 distance from 0.50" is not in the evidence (correct arithmetic) |
| baseline | `fl-nba-cle-chi-pm-vs-kalshi` (1 of 5) | strict policy: derived bid/ask spreads ("0.015", "0.005") are not in the evidence |

The verifier was not changed after the run; the "<n> may" false positive hit each arm once in the
loop and does not change any comparison. The set is near the ceiling for every arm, so it cannot
resolve quality differences smaller than about 1–2 pp (see the CIs).

Spend: main run US$ 4.27; all runs together ≈ US$ 6.06 (pilots 0.94, two discarded runs 0.83, smoke
test 0.02), under the US$ 15 cap.

## Question

Can NVIDIA NeMo Switchyard **suggest the answer model** in the SportsClaw relay (without touching
skill/tool selection) while `machina-ai` keeps validating destinations, credentials and
fallbacks, and does it beat a **simple escalation rule** without hurting quality?

Three arms, **same frozen evidence, same prompt, same verifier**, at most two answer attempts each:

| Arm | Attempt 1 | Correction after a rejected draft |
|---|---|---|
| `baseline` | `gemini-4-hydrogen` (today's relay answer model: `SPORTSCLAW_MODEL` on `sportsclaw-machina-sportsclaw-relay`, read 2026-12-03) | same model (the relay runs its evidence gate with `SPORTSCLAW_EVIDENCE_ACTION=correct`) |
| `rule` | `gemini-3.5-flash-lite`; `gemini-4-hydrogen` if any tool call in the turn failed | `gemini-4-hydrogen` |
| `stage` | Switchyard `stage_router` v0.4.0, `efficient_first`, `confidence_threshold=0.5`, **no classifier/judge**, data tools mapped to `tool_semantics.observe` | Stage again, after the rejected draft is fed back as a failed `evidence_check` tool result (same session id, so holds/repeated-failure state carry over) |

`gemini-3.5-flash-lite` is the efficient tier because it is `machina-ai`'s repository default chat
model; the capable tier is today's relay model. Both arms that route can only pick from that pair.

## What is frozen

- **Replay set** — [`cases.jsonl`](cases.jsonl), built by [`build_cases.py`](build_cases.py). US flow: market
  "where it stands", **"What changed?" follow-ups** with the previous answer in the conversation,
  other follow-ups with context, scores, injuries, harder/perturbed variants (ranking, cross-venue,
  arithmetic, wrong premise), **missing evidence** and **tool failure**. Gold (key figures, expected
  abstention, required wording) is derived from the evidence by code, never typed by hand.
- **Evidence** — [`evidence/`](evidence/), captured ONCE with the `sports-skills` CLI (0.42.0) against
  real public data (Polymarket, Kalshi, ESPN) by [`capture_evidence.py`](capture_evidence.py).
  `snapshot_A` (2026-12-03 15:44–15:45 UTC) and `snapshot_B` (16:20 UTC) feed the "What changed?"
  cases: the previous answer quotes A, the tool in the current turn returns B. Each record keeps
  `read_at` (when the engine received it) and the hash of the untrimmed CLI output.
  Tool failures are **synthetic** (frozen error text in place of the result; `synthetic: true`).
- **Prompt** — verbatim production sections (`sportsclaw` `src/prompts/sections.ts`: Identity, Tool Use,
  Failure Discipline, Forecast Grounding; `sportsclaw-machina` `buildWebBlock()` for the web app:
  sections "What changed / Hypotheses / Limits", every fact with venue and read time, exact
  Polymarket link) plus one line saying the tools already ran. Thinking budget 8192 and max output
  16384, the relay defaults.
- **Verifier** — [`verifier.py`](verifier.py), deterministic, no model call. The same `check()` runs
  in the loop for every arm (gold-free: every figure, venue, link, clock time and date must come from
  this turn's tool results or the conversation; market answers must name the venue and the read
  time). `grade()` adds the gold (key figures present, correct abstention, "first look"/"unchanged"
  wording) and decides `correct`. It was calibrated on pilot runs (excluded from the results) and
  frozen before the main run; its SHA-256 is in every raw header.

## The `machina-ai` fit

Every answer call of every arm goes through the **real** `machina-ai` `Router`
(`connectors/machina-ai/machina-ai.py` from this branch) with an injected bench adapter that calls the
Gemini API. The routing suggestion (static, rule or Stage) is only a `model` on an `invoke_chat`
request; `PolicyEngine` validates it against the operator allowlist and credential binding before
anything is sent, and retries/fallbacks stay router-owned. [`fit_check.py`](fit_check.py) proves the
boundary offline (no network) and writes [`results/fit_check.json`](results/fit_check.json):

| Check | Request | Outcome | Provider called? |
|---|---|---|---|
| Repo default policy, today's relay model | `vertex_ai` / `gemini-4-hydrogen` | rejected, `policy_model_not_allowed` | no |
| Repo default policy, Gemini API provider | `google_ai_studio` / `gemini-4-hydrogen` | rejected, `policy_provider_not_allowed` | no |
| Bench overlay, efficient suggestion | `google_ai_studio` / `gemini-3.5-flash-lite` | allowed | yes, exactly that model |
| Bench overlay, capable suggestion | `google_ai_studio` / `gemini-4-hydrogen` | allowed | yes, exactly that model |
| Bench overlay, out-of-policy suggestion | `google_ai_studio` / `gemini-4-neon` | rejected, `policy_model_not_allowed` | no |
| Bench overlay, credential missing | `google_ai_studio` / `gemini-3.5-flash-lite` | rejected, `credential_missing` | no |
| Operator fallback configured | primary `google_ai_studio` / `gemini-3.5-flash-lite` | fallback plan `vertex_ai` / `gemini-3.5-flash-lite` comes from the operator overlay, not from Stage | — |
| Policy gate overhead (500 calls) | `PolicyEngine.route` | p50 24.3 µs, p95 24.7 µs | — |

What this means for the fit:

- **It fits.** A Stage suggestion becomes a `model` on an `invoke_chat` request. machina-ai treats it like
  any caller-supplied model: allowlisted or rejected before the network, credential resolved by the
  router, retries/fallbacks planned by the router. Stage never sees a credential or an endpoint, and an
  out-of-policy suggestion cannot leak through.
- **One prerequisite found.** Today's relay answer model (`gemini-4-hydrogen`) is **not** in machina-ai's
  repository default allowlist, and the relay calls Gemini directly today, not through machina-ai.
  Putting machina-ai in the answer path needs an operator overlay that allows the capable model and
  binds its credential (the bench overlay is in `harness.ROUTER_OVERLAY`; it is runtime-only, never
  committed to a template).
- **Overhead is negligible next to the model call**: policy gate ~25 µs; the Stage decision (IR decode +
  `run_stream`, in-process) was p50 1.5 ms / p95 2.5 ms in the run (see the results above).

## Run hygiene (timeouts, retries, discarded runs)

- **Per-request timeout: 60 s of wall-clock time**, enforced by a watchdog thread around each Gemini
  API request (`harness._post_with_wall_deadline`). A timeout is a transient `provider_timeout`, so
  machina-ai's own retry (`retries: 1`, inside its 120 s total deadline) applies, and that retry
  **is** counted in the latency, as it would be in production.
- **Bench-level re-dispatch**, outside the answer path: when the router gives up on a transient error
  (back-off 5/15/30/60 s), or when the machine slept during a call (wall clock and
  `CLOCK_UPTIME_RAW` diverge by more than 2 s), the call is re-sent. Those discarded calls and their
  waits are **excluded** from latency and arm cost and counted per row (`infra_retries`,
  `infra_cost_usd`); they still count against the spend cap.
- `run_replay.py --resume <raw files>` runs only the (repeat, case, arm) jobs without a clean row, and
  `summarize.py` keeps one row per job (a clean row wins over an errored one).
- **Two earlier runs were discarded** and are kept for audit in
  [`results/discarded/`](results/discarded/) (gzipped): both ran while the laptop lid was closed (macOS
  clamshell sleep from 2026-12-03 16:24 UTC, then Maintenance Sleep/DarkWake cycles). Calls hung in SSL
  reads or failed with transport errors (693 of 720 rows in the second run), and even the rows that
  answered fell within seconds of sleep/wake events, so their latencies are not comparable. The
  results above come from one clean run with the machine awake (0 errors, 0 infra retries).

## Why Stage behaves like it does here (offline, no spend)

[`stage_sensitivity.py`](stage_sensitivity.py) asks Stage, for every case, which tier it picks for the
first attempt and for the correction after one rejected draft
([`results/stage_sensitivity.json`](results/stage_sensitivity.json), 48 cases):

| `confidence_threshold` | Attempt 1 on the capable model | Correction on the capable model | Routed exactly like the simple rule |
|---|---|---|---|
| **0.5** (recommended default, used in the run) | 1 case (`tf-pm-repeated-timeout`, the only *repeated identical* tool failure) | 1 / 48 | 1 / 48 |
| 0.45 | the 5 tool-failure cases | 48 / 48 | **48 / 48** |
| 0.0 | the 5 tool-failure cases | 48 / 48 | **48 / 48** |

Without a classifier/judge, Stage's only signals in this flow are tool-result errors and repetition.
At 0.5 a single tool failure or a rejected draft does not cross the bar, so Stage stays on the efficient
model almost always; at any threshold that does react to them it makes exactly the simple rule's
choices. So judge-less Stage is either the rule itself (threshold ≤ 0.45) or "efficient unless the same
failure repeats" (0.5). The live run shows the second is cheaper than the rule on this set only because
escalating to the capable model bought nothing here; a one-line rule gets the same result.

## What was and wasn't measured

Measured:

- Real answer-model calls to the Gemini API (`gemini-4-hydrogen`, `gemini-3.5-flash-lite`) through the
  real `machina-ai` `Router`; real token usage, real latency, cost from list prices (thinking billed
  as output).
- Real Switchyard Stage v0.4.0 decisions, in-process, one router per (arm, case) so session state carries
  over between the draft and its correction.
- Real public evidence (Polymarket, Kalshi, ESPN via `sports-skills` 0.42.0), captured once and frozen.

Not measured:

- **Time to first useful answer is the answer step only** (model call(s) + verifier + routing), from the
  moment the frozen tool results are in hand. Tool latency, network to the user, streaming and the web
  client are not included. The web baseline latency is measured separately.
- Tool failures are **synthetic** (frozen error text); no real tool was down.
- The production evidence verifier (Jev 1.14.0, generative, `action=correct`) was **not** run. Every arm
  uses the same deterministic stand-in (`verifier.py`), in the loop and for grading.
- The relay itself, the Vercel transport, Anthropic and Azure OpenAI were not run.
  `ANTHROPIC_API_KEY` is absent; `AZURE_OPENAI_API_KEY` is present without an endpoint. Only
  `GEMINI_API_KEY` was used.
- Stage with a classifier/judge (out of scope by request).
- "What changed?" deltas are small and real: between snapshot A (15:44 UTC) and B (16:20 UTC) 8 of
  the 10 markets did not move, 2 moved 1 point. Those cases mostly test that the model does not invent
  a move.

## Reproduce

```bash
python3 -m venv /tmp/sy-venv && /tmp/sy-venv/bin/pip install -r spikes/switchyard-v040-replay/requirements.txt
# evidence is committed; re-capturing changes every number
/tmp/sy-venv/bin/python spikes/switchyard-v040-replay/build_cases.py
/tmp/sy-venv/bin/python spikes/switchyard-v040-replay/fit_check.py
/tmp/sy-venv/bin/python spikes/switchyard-v040-replay/stage_sensitivity.py
/tmp/sy-venv/bin/python spikes/switchyard-v040-replay/run_replay.py --estimate --repeats 5
# the main run (GEMINI_API_KEY from the environment; ~US$ 4.3, cap stops it at 10)
/tmp/sy-venv/bin/python spikes/switchyard-v040-replay/run_replay.py --repeats 5 --cap 10 --concurrency 4 --seed 20261203
# if interrupted: --resume spikes/switchyard-v040-replay/results/raw_<id>.jsonl runs only the missing jobs
/tmp/sy-venv/bin/python spikes/switchyard-v040-replay/summarize.py spikes/switchyard-v040-replay/results/raw_*.jsonl*
```

## Guardrails honoured

- No workflow/template gains a provider, credential, endpoint, fallback or remap field;
  `scripts/check-machina-ai-policy.py all --require-semantic` and
  `scripts/check-ai-command-inventory.py` pass with this directory in the tree.
- The Switchyard package lives in a throwaway venv ([`requirements.txt`](requirements.txt)), never in
  `machina-client-api`.
- No key is written anywhere: the bench reads `GEMINI_API_KEY` from the environment at run time.
- Hard spend cap per run (`--cap`), checked before every call.
