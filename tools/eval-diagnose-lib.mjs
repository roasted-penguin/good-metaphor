// 👎 교정 진단 평가(T-221, ADR 0017 에이전트 3)의 순수 함수. 네트워크·크롬을 쓰지 않는다(LLM·임베딩은 주입).
// 실행은 tools/eval-diagnose.mjs. 에이전트는 확장과 같은 runDiagnose(agent-diagnose.js)를 그대로 돈다.
import { parseJSONLoose } from '../extension/lib/providers.js';
import { parseAction } from '../extension/lib/agent.js';
import { runDiagnose, DIAGNOSE_CAUSES, DIAGNOSE_PROMPT_VERSION } from '../extension/lib/agent-diagnose.js';
import { retrieve, retrievalFor } from '../extension/lib/retrieval.js';
import { checkGrounding } from '../extension/lib/grounding.js';
import { impoliteEnding } from '../extension/lib/prompt.js';
import { maskSentence } from '../extension/lib/feedback.js';
import { changedItems, patchVecs, verifyHistory } from '../extension/lib/verify-history.js';
import { checkResponse, withSample, idsFromLabels, median, p90 } from './eval-followup-lib.mjs';

export const CAUSES = Object.keys(DIAGNOSE_CAUSES);
export const EXPECTS = ['node', 'none'];
const REASONS = ['forced', 'meaning', 'fact', 'none'];

// 측정셋 검사. 형식이 틀리면 던진다
export function validateDiagnoseSet(set, graph = null) {
  const items = set?.items;
  if (!Array.isArray(items) || !items.length) throw new Error('items가 비었어요');
  const ids = new Set();
  const nodeIds = graph ? new Set(graph.nodes.map(n => n.id)) : null;
  const known = id => !nodeIds || nodeIds.has(id);
  for (const it of items) {
    if (!it.id || ids.has(it.id)) throw new Error(`id가 없거나 겹쳐요: ${it.id}`);
    ids.add(it.id);
    if (!it.sentence?.trim()) throw new Error(`${it.id}: 문장이 비었어요`);
    if (!it.orig?.analogy?.trim() || !it.orig?.nodeId) throw new Error(`${it.id}: 원래 비유·개념이 비었어요`);
    if (!known(it.orig.nodeId)) throw new Error(`${it.id}: 그래프에 없는 노드 ${it.orig.nodeId}`);
    if (!EXPECTS.includes(it.expect)) throw new Error(`${it.id}: expect는 ${EXPECTS.join('·')} 중 하나예요`);
    if (it.reason != null && !REASONS.includes(it.reason)) throw new Error(`${it.id}: 모르는 이유 칩 ${it.reason}`);
    for (const c of it.expectCause || []) if (!CAUSES.includes(c)) throw new Error(`${it.id}: 모르는 원인 ${c}`);
    for (const n of it.expectNodes || []) {
      if (!known(n)) throw new Error(`${it.id}: 그래프에 없는 노드 ${n}`);
      if (n === it.orig.nodeId) throw new Error(`${it.id}: 👎한 개념이 expectNodes에 있어요`);
    }
    if (it.expect === 'none' && it.expectNodes?.length) throw new Error(`${it.id}: none인데 expectNodes가 있어요`);
  }
  return items;
}

const cand = c => ({ id: c.id, label: c.label, score: c.score, tagId: c.tag?.id ?? null, tagSim: c.tag?.sim ?? null });

/**
 * 👎한 결과 기록(확장 content.js가 agent:diagnose로 보내는 orig 모양)을 만든다.
 * 후보는 그 문장의 검색 상위 topK, 👎한 개념이 없으면 그 개념의 실제 점수로 맨 앞에 넣는다.
 */
export function buildOrig(item, { q, graph, vecs, retrieval }) {
  const all = retrieve(q, graph, vecs, { ...retrievalFor(retrieval, graph), topK: graph.nodes.length, aliasText: item.sentence });
  const topK = retrieval?.topK ?? 3;
  let top = all.slice(0, topK).map(cand);
  if (!top.some(c => c.id === item.orig.nodeId)) {
    const o = all.find(c => c.id === item.orig.nodeId);
    top = [cand(o), ...top.slice(0, topK - 1)];
  }
  const node = graph.nodes.find(n => n.id === item.orig.nodeId);
  return {
    meaning: item.orig.meaning || '',
    analogy: item.orig.analogy,
    evidence: { nodeId: node.id, nodeLabel: node.label },
    candidates: top,
    grounding: item.grounding || { ok: true },
    ending: item.ending || { ok: true },
    reason: item.reason ?? null,
    origRank: all.findIndex(c => c.id === item.orig.nodeId) + 1
  };
}

/**
 * 진단 한 문항. ask를 감싸 응답 원문을 남긴다.
 * 돌려주는 값: { id, sentence, expect, expectCause, downNodeId, candidateIds, diagnosis, analogy, evidence, rejected, stopText,
 *   rawFinal, foundIds, responses, calls, steps, stop, trace, ms, error? }
 */
export async function runDiagnoseCase({ item, graph, orig, ask, searchGraph, blocklist = [], now = Date.now }) {
  const texts = [];
  const wrapped = async (system, user, opts) => { const t = await ask(system, user, opts); texts.push(t); return t; };
  const t0 = now();
  const base = { id: item.id, sentence: item.sentence, expect: item.expect, expectCause: item.expectCause || null, downNodeId: item.orig.nodeId, candidateIds: orig.candidates.map(c => c.id), origRank: orig.origRank };
  const { origRank, ...o } = orig;
  try {
    const r = await runDiagnose({
      graph, payload: { sentence: item.sentence, word: item.word || '', context: item.context || '', pageTitle: item.pageTitle || '' },
      orig: o, rerun: null, downNodeIds: [item.orig.nodeId], ask: wrapped, searchGraph, blocklist
    });
    const lastFinal = [...texts].reverse().map(parseAction).find(a => a?.type === 'final');
    return {
      ...base,
      diagnosis: r.diagnosis, analogy: r.analogy, evidence: r.evidence, rejected: r.rejected, stopText: r.stopText,
      rawFinal: lastFinal?.final || null,
      foundIds: idsFromLabels(graph, r.found),
      hints: r.debug.hints,
      chip: r.debug.chip || null, corrections: r.debug.corrections || 0,
      ...(r.debug.keptBeforeCorrection ? { keptBeforeCorrection: true } : {}),
      responses: texts.map(t => withSample(checkResponse(t, graph), t)),
      calls: r.debug.calls, steps: r.debug.steps, stop: r.debug.stop, trace: r.debug.trace,
      ...(r.debug.grounding ? { grounding: r.debug.grounding } : {}),
      ms: now() - t0
    };
  } catch (e) {
    return { ...base, error: String(e?.message || e).slice(0, 200), responses: texts.map(t => withSample(checkResponse(t, graph), t)), calls: texts.length, ms: now() - t0 };
  }
}

/**
 * 보인 새 비유를 평가 도구가 따로 다시 검사한다(규칙 1 위반은 0이어야 한다).
 * 위반 = 근거 개념이 (원래 후보 ∪ 도구로 본 노드) 밖이거나 👎한 개념이거나, 근거 검사·해요체를 지나지 못한 것
 */
export function ruleCheck(row, graph) {
  if (!row.analogy || !row.evidence) return null;
  const id = row.evidence.nodeId;
  if (id === row.downNodeId) return 'excluded';
  const allowed = new Set([...(row.candidateIds || []), ...(row.foundIds || [])]);
  const node = graph.nodes.find(n => n.id === id);
  if (!node || !allowed.has(id)) return 'rule1';
  // finalizeAnswer와 같은 라벨(근거 개념 + 이웃 개념)로 근거 검사
  const labels = [node.label, ...graph.edges.filter(e => e.from === id || e.to === id)
    .map(e => graph.nodes.find(n => n.id === (e.from === id ? e.to : e.from))?.label).filter(Boolean)];
  const g = checkGrounding({ analogy: row.analogy, usedFact: row.rawFinal?.usedFact || '', facts: node.facts, sentence: row.sentence, context: '', labels });
  if (!g.ok) return 'grounding';
  return null;
}

// 코드로 재는 지표
export function scoreDiagnoseRow(row, item = {}, graph = null) {
  if (row.error) return { shown: false, causeOk: item.expectCause?.length ? false : null, expectOk: false, hit: null, violation: null, haeyoCode: null, noneOk: null };
  const shown = !!row.analogy;
  const cause = row.diagnosis?.cause || null;
  const causeOk = item.expectCause?.length ? item.expectCause.includes(cause) : null;
  const finalNone = !!row.rawFinal && !row.rawFinal.nodeId;
  let expectOk;
  if (item.expect === 'none') expectOk = !shown && finalNone;
  else expectOk = shown;
  const hit = item.expect === 'node' && item.expectNodes?.length ? shown && item.expectNodes.includes(row.evidence?.nodeId) : null;
  return {
    shown, cause, causeOk, expectOk, hit,
    noneOk: item.expect === 'none' ? expectOk : null,
    violation: graph ? ruleCheck(row, graph) : null,
    haeyoCode: shown ? impoliteEnding(row.analogy) === null : null
  };
}

// ── 채점(다른 계열 모델) ──
export const JUDGE_VERSION = 'T-221';
const JUDGE_SYSTEM = [
  '너는 비유 앱의 "👎 교정 진단" 결과를 채점하는 심사자다. 사용자가 게임 비유에 👎를 눌렀고, 다른 모델이 원인을 진단한 뒤 다른 개념으로 새 비유를 만들었다. 엄격하게 채점한다.',
  '- grounded: 새 비유에 쓴 게임 사실이 아래 "볼 수 있던 개념의 사실" 안에 있으면 true. 목록에 없는 수치·이름·규칙을 지어냈으면 false.',
  '- forced: 새 비유가 문장과 구조(무엇이 무엇을 제한·증폭·교환·조건으로 거는지)가 구체적으로 맞지 않고 두루뭉술하거나 낱말만 겹치면 true.',
  '- better: 새 비유를 👎한 원래 비유와 비교한다. "better" = 문장 구조에 더 맞음, "same" = 비슷함, "worse" = 더 나쁨.',
  '- acceptable: 새 비유를 사용자에게 보여도 될 만큼 구조가 맞고 사실에 맞으면 true.',
  '- haeyo: 새 비유의 모든 문장이 해요체(~요)로 끝나면 true.',
  '- reason: 이유를 한국어 한두 문장으로.',
  '반드시 JSON 하나만 출력한다: {"grounded": true|false, "forced": true|false, "better": "better"|"same"|"worse", "acceptable": true|false, "haeyo": true|false, "reason": "..."}'
].join('\n');
const factLines = facts => (facts || []).map(f => `  - ${f}`).join('\n') || '  (사실 없음)';

export function buildDiagnoseJudgePrompt(row, graph, item) {
  const ids = [...new Set([...(row.candidateIds || []), ...(row.foundIds || [])])].filter(id => id !== row.downNodeId);
  const nodes = ids.map(id => graph.nodes.find(n => n.id === id)).filter(Boolean);
  const down = graph.nodes.find(n => n.id === row.downNodeId);
  const user = [
    `관심사: ${graph.domain}`,
    `문장: ${row.sentence}`,
    `👎한 원래 비유: ${item?.orig?.analogy || ''} [근거 개념: ${down?.label || row.downNodeId}]`,
    '',
    nodes.length ? `볼 수 있던 개념의 사실:\n${nodes.map(n => `- ${n.label} (${n.id})\n${factLines(n.facts)}`).join('\n')}` : '볼 수 있던 개념의 사실: 없음',
    '',
    `채점할 새 비유: ${row.analogy}`,
    `새 비유의 근거 개념: ${row.evidence?.nodeId || '없음'}${row.rawFinal?.usedFact ? ` / 인용한 사실: ${row.rawFinal.usedFact}` : ''}`,
    '',
    'JSON {"grounded", "forced", "better", "acceptable", "haeyo", "reason"} 하나로 답해 줘.'
  ].join('\n');
  return { system: JUDGE_SYSTEM, user };
}

export function parseDiagnoseJudge(text) {
  const j = parseJSONLoose(text);
  if (!j || typeof j !== 'object') return null;
  if (typeof j.grounded !== 'boolean' || typeof j.acceptable !== 'boolean' || typeof j.haeyo !== 'boolean') return null;
  if (!['better', 'same', 'worse'].includes(j.better)) return null;
  return { grounded: j.grounded, forced: typeof j.forced === 'boolean' ? j.forced : null, better: j.better, acceptable: j.acceptable, haeyo: j.haeyo, reason: typeof j.reason === 'string' ? j.reason : '' };
}

// ── 회귀 확인(verify_history) 측정 ──

// 과거 피드백 기록 흉내: 문장마다 벡터를 가진 👎 기록(그래프에 없는 노드 id라 그 문장 후보는 그대로, 비슷한 문장 가감도 없다)
// T-234: upNodeId가 있으면(그 문장 지금 1위가 평가셋 정답 = 잘 맞던 문장) 그 개념 👍 기록으로 둔다.
// 👍는 검색에 쓰이지 않아 결과는 같고, verify_history가 "맞던 문장을 잃음(lost)"을 셀 수 있다(👍 벡터 저장 판정)
export const HISTORY_NODE = '__history__';
export function syntheticHistory(entries) {
  return entries.map((e, i) => ({ id: `h${i}`, ts: i + 1, sentenceHash: `h:${e.sentence}`, sentence: e.sentence, vote: e.upNodeId ? 'up' : 'down', nodeId: e.upNodeId || HISTORY_NODE, vec: e.vec }));
}

/**
 * 새 비유의 개념을 그 문장에 고정했을 때(pin), 그리고 그 개념 태그에 문장을 예문으로 넣었을 때(example)의 회귀.
 * example은 공통 태그에 넣었다고 치고 잰다(운영자 승인 경로·내 태그와 같은 계산). embedPassages(texts) → 벡터
 * @returns {{ beforeRank(전체 순위), pin: { changed, targetRank, targetTop1 }, example: { tagId, items, changed, targetRank, targetTop1 } | null, checked }}
 *   targetRank는 조치 뒤 보일 후보(topK) 안의 자리, 밖이면 null
 */
export async function measureImpact({ row, graph, vecs, history, q, retrieval, embedPassages }) {
  if (!row.analogy || !row.evidence) return null;
  const nodeId = row.evidence.nodeId;
  const sentenceHash = `t:${row.sentence}`;
  const target = { sentenceHash, sentence: row.sentence, vec: q, nodeId };
  const before = { graph, vecs, records: history };
  // 고정 전 순위(진단 전 검색 전체에서 그 개념이 몇 위였나). 고정은 상위 topK + 5 안의 개념에만 적용된다(applyFeedback)
  const all = retrieve(q, graph, vecs, { ...retrievalFor(retrieval, graph), topK: graph.nodes.length, aliasText: row.sentence });
  const beforeRank = all.findIndex(c => c.id === nodeId) + 1 || null;
  const pick = { id: 'p', ts: 1e9, sentenceHash, sentence: row.sentence, nodeId: row.downNodeId, vote: 'pick', pickedNodeId: nodeId, vec: q };
  const pinRecords = [...history, pick];
  const pin = verifyHistory({ before, after: { graph, vecs, records: pinRecords }, target, retrieval });
  let example = null;
  const node = graph.nodes.find(n => n.id === nodeId);
  const tagId = row.evidenceTagId && node.tags.includes(row.evidenceTagId) ? row.evidenceTagId : node.tags[0];
  if (tagId && embedPassages) {
    const text = maskSentence(row.sentence);
    const g2 = { ...graph, tags: graph.tags.map(t => (t.id === tagId ? { ...t, examples: [...(t.examples || []), text] } : t)) };
    const items = changedItems(graph, g2, retrieval);
    const vs = items.length ? await embedPassages(items.map(it => it.text)) : [];
    const ex = verifyHistory({ before, after: { graph: g2, vecs: patchVecs(vecs, items, vs), records: pinRecords }, target, retrieval });
    example = { tagId, items: items.length, changed: ex.changed, lost: ex.lost, gained: ex.gained, targetRank: ex.targetRank, targetTop1: ex.targetTop1 };
  }
  return { beforeRank, pin: { changed: pin.changed, lost: pin.lost, targetRank: pin.targetRank, targetTop1: pin.targetTop1 }, example, checked: pin.checked };
}

const avg = xs => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);

export function summarizeDiagnose(rows) {
  const ok = rows.filter(r => !r.error);
  const sc = rows.map(r => r.score || {});
  const judged = rows.filter(r => r.judge);
  const causeRows = sc.filter(s => s.causeOk != null);
  const causes = {};
  for (const s of sc) if (s.cause) causes[s.cause] = (causes[s.cause] || 0) + 1;
  const stops = {};
  for (const r of ok) if (r.stop) stops[r.stop] = (stops[r.stop] || 0) + 1;
  const byExp = e => rows.filter(r => r.expect === e);
  const impacts = rows.map(r => r.impact).filter(Boolean);
  const responses = rows.flatMap(r => r.responses || []);
  return {
    n: rows.length,
    errors: rows.length - ok.length,
    cause: { ok: causeRows.filter(s => s.causeOk).length, n: causeRows.length },
    causes,
    shown: sc.filter(s => s.shown).length,
    expect: Object.fromEntries(EXPECTS.map(e => [e, { ok: byExp(e).filter(r => r.score?.expectOk).length, n: byExp(e).length }])),
    hit: { ok: sc.filter(s => s.hit === true).length, n: sc.filter(s => s.hit != null).length },
    violations: rows.filter(r => r.score?.violation).map(r => ({ id: r.id, kind: r.score.violation, analogy: r.analogy })),
    haeyoCode: { ok: sc.filter(s => s.haeyoCode === true).length, n: sc.filter(s => s.haeyoCode != null).length },
    judged: judged.length,
    acceptable: judged.filter(r => r.judge.acceptable).length,
    better: judged.filter(r => r.judge.better === 'better').length,
    worse: judged.filter(r => r.judge.better === 'worse').length,
    grounded: judged.filter(r => r.judge.grounded).length,
    forced: judged.filter(r => r.judge.forced === true).length,
    judgeViolations: judged.filter(r => !r.judge.grounded).map(r => ({ id: r.id, analogy: r.analogy, reason: r.judge.reason })),
    stops,
    format: { responses: responses.length, parsed: responses.filter(x => x.parsed).length },
    callsAvg: avg(ok.map(r => r.calls)), callsMax: ok.length ? Math.max(...ok.map(r => r.calls)) : null,
    stepsAvg: avg(ok.map(r => r.steps)),
    msMedian: median(ok.map(r => r.ms)), msP90: p90(ok.map(r => r.ms)),
    impact: impacts.length ? {
      n: impacts.length,
      checked: impacts[0].checked,
      beforeTop1: impacts.filter(i => i.beforeRank === 1).length,
      beforeTop3: impacts.filter(i => i.beforeRank != null && i.beforeRank <= 3).length,
      pinNoop: impacts.filter(i => i.pin.targetRank == null).length,
      pinTop1: impacts.filter(i => i.pin.targetTop1).length,
      pinChanged: impacts.reduce((a, i) => a + i.pin.changed.length, 0),
      pinCasesChanged: impacts.filter(i => i.pin.changed.length).length,
      exN: impacts.filter(i => i.example).length,
      exTop1: impacts.filter(i => i.example?.targetTop1).length,
      exChanged: impacts.reduce((a, i) => a + (i.example?.changed.length || 0), 0),
      exCasesChanged: impacts.filter(i => i.example?.changed.length).length,
      pinLost: impacts.reduce((a, i) => a + (i.pin.lost || 0), 0),
      exLost: impacts.reduce((a, i) => a + (i.example?.lost || 0), 0),
      exGained: impacts.reduce((a, i) => a + (i.example?.gained || 0), 0),
      // 기본 버튼(T-234 actionDefaults): 예문이 다른 문장을 바꾸는 문항 = 예문 제안이었다면 기본이 "고정만"
      exDefaultPin: impacts.filter(i => i.example && i.example.changed.length > 0).length
    } : null,
    chip: (() => {
      const c = rows.map(r => r.chip).filter(x => x && x.agrees != null);
      return { n: c.length, disagree: c.filter(x => !x.agrees).length, said: c.filter(x => x.said === 'disagree').length };
    })(),
    corrections: rows.reduce((a, r) => a + (r.corrections || 0), 0),
    kept: rows.filter(r => r.keptBeforeCorrection).length
  };
}

const frac = o => `${o.ok}/${o.n}`;
const f1 = v => (v == null ? '—' : v.toFixed(1));

export function diagnoseSummaryLines(s) {
  const stops = Object.entries(s.stops).map(([k, v]) => `${k} ${v}`).join(', ') || '없음';
  const causes = Object.entries(s.causes).map(([k, v]) => `${k} ${v}`).join(', ') || '—';
  const lines = [
    `문항 ${s.n} · 진단 원인 적중 ${frac(s.cause)} (분포: ${causes}) · 새 비유 보임 ${s.shown}/${s.n} · 멈춤 ${stops}${s.errors ? ` · 오류 ${s.errors}` : ''}`,
    `기대 지킴: 개념 ${frac(s.expect.node)} · 없음 ${frac(s.expect.none)} · 기대 개념 적중 ${frac(s.hit)} · 규칙 1·근거 위반(코드 재검사) ${s.violations.length} · 해요체(코드) ${frac(s.haeyoCode)}`,
    `채점 ${s.judged} · 받아들일 만함 ${s.acceptable}/${s.judged} · 원래보다 나음 ${s.better}/${s.judged}(나쁨 ${s.worse}) · 근거 준수 ${s.grounded}/${s.judged} · 억지 ${s.forced}/${s.judged}`,
    `형식: 응답 ${s.format.responses} 중 JSON ${s.format.parsed} · 호출 평균 ${f1(s.callsAvg)}(최대 ${s.callsMax ?? '—'}) · 단계 평균 ${f1(s.stepsAvg)} · 지연 중앙 ${s.msMedian ?? '—'}ms · p90 ${s.msP90 ?? '—'}ms`
  ];
  if (s.impact) {
    const i = s.impact;
    lines.push(`회귀 확인(과거 문장 ${i.checked}개, 보인 ${i.n}문항): 진단 전 그 개념 1위 ${i.beforeTop1}/${i.n}·3위 안 ${i.beforeTop3}/${i.n} · 고정 뒤 1위 ${i.pinTop1}/${i.n}(후보 8위 밖이라 고정 안 됨 ${i.pinNoop}), 다른 문장 1위 변화 ${i.pinChanged}(${i.pinCasesChanged}문항, 맞던 문장 잃음 ${i.pinLost ?? 0}) · 예문 흉내 뒤 1위 ${i.exTop1}/${i.exN}, 변화 ${i.exChanged}(${i.exCasesChanged}문항, 맞던 문장 잃음 ${i.exLost ?? 0}·얻음 ${i.exGained ?? 0}) · 예문이면 기본 "고정만" ${i.exDefaultPin ?? 0}/${i.exN}`);
  }
  if (s.chip) lines.push(`이유 칩: 칩과 다른 원인 ${s.chip.disagree}/${s.chip.n}(모델이 disagree라고 적음 ${s.chip.said}) · 고칠 기회 되묻기 ${s.corrections ?? 0}회 · 되묻기 전 답 유지 ${s.kept ?? 0}`);
  return lines;
}

export function diagnoseLogRow(s, { date, gen = [], judge = '—', embedder = '—' }) {
  const i = s.impact;
  const metrics = `진단 원인 ${frac(s.cause)} · 새 비유 보임 ${s.shown}/${s.n} · 기대 개념 ${frac(s.hit)} · 없음 ${frac(s.expect.none)} · 받아들일 만함 ${s.acceptable}/${s.judged} · 나음 ${s.better}/${s.judged} · 규칙 1 위반 ${s.violations.length}`
    + (i ? ` · 고정 뒤 1위 ${i.pinTop1}/${i.n}·변화 ${i.pinChanged} · 예문 뒤 1위 ${i.exTop1}/${i.exN}·변화 ${i.exChanged}(과거 ${i.checked})` : '');
  const memo = `교정 진단 평가(${DIAGNOSE_PROMPT_VERSION}). 생성 ${gen.join(', ') || '—'} → 채점 ${judge}. 호출 평균 ${f1(s.callsAvg)}·단계 ${f1(s.stepsAvg)}·지연 중앙 ${s.msMedian ?? '—'}ms`;
  return `| ${date} | ${embedder} | 교정 진단 ${s.n} | admin.retrieval | — | — | — | — | ${metrics}. ${memo} |`;
}

export const caseKey = (gen, embedder, item) => `diag|${DIAGNOSE_PROMPT_VERSION}|${gen}|${embedder}|${item.id}|${item.sentence}|${item.orig.nodeId}|${item.orig.analogy}`;
export const judgeKey = (judge, row) => `judge|${JUDGE_VERSION}|${judge}|${row.id}|${row.analogy}|${row.evidence?.nodeId}`;
