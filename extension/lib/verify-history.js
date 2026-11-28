// 교정 진단의 회귀 확인(T-221, ADR 0017 에이전트 3 `try_fix`·`verify_history`). chrome.* 를 쓰지 않는 순수 모듈이다.
// 사용자가 진단 말풍선에서 "이 비유로 고정"(피드백 층 pick)이나 "고정하고 예문으로 넣기"(내 태그 예문)를 누르기 전에,
//   1) try_fix: 그 조치를 기록·오버레이 사본에 적용하고(저장하지 않는다)
//   2) verify_history: 이 기기의 과거 피드백 기록(문장 벡터 vec가 있는 것, T-130)을 조치 전·후 그래프로 다시 검색해
//      1위가 바뀌는 문장을 센다. 그 문장 자체에서는 고른 개념이 1위가 되는지도 본다.
// 검색은 호버(background explain)와 같은 규칙: retrieve(topK + 5, 비슷한 문장 메모리, 별칭) → 제보 노드 빼기 → applyFeedback.
// 임베딩은 하지 않는다. 바뀐 그래프 항목(예문이 붙은 태그와 그 태그를 가진 노드 글)은 changedItems로 골라 부르는 쪽이 임베딩해 넘긴다.
import { retrieve, retrievalFor } from './retrieval.js';
import { applyFeedback, similarMemory, addRecord, maskSentence } from './feedback.js';
import { mergeGraphs, embedItems } from './graph.js';
import { syncCorrectionExamples } from './corrections.js';

export const HISTORY_MAX = 200; // 다시 검색할 과거 문장 상한(최근 것부터)
export const SAMPLE_MAX = 3;    // 말풍선에 보일 바뀐 문장 예시 수

// 그 기록이 말하는 "맞는 개념"(T-234): 👍 = 그때 근거 개념, 고정 = 고른 개념, 👎 = 모름(null)
const expectOf = r => (r.vote === 'up' ? r.nodeId || null : r.vote === 'pick' ? r.pickedNodeId || null : null);

/**
 * 과거 피드백 기록 → 다시 검색할 문장. 문장(sentenceHash)마다 벡터가 있는 가장 최근 기록 하나.
 * 벡터는 👎·고정 기록과 T-234부터 👍 기록에 있다(그 전 👍는 벡터가 없어 빠진다).
 * expect: 그 기록이 말하는 맞는 개념(👍·고정), 👎면 null
 * @returns {Array<{ sentenceHash, sentence, vec, expect }>} 최근 것부터 max개
 */
export function historyQueries(records, { skip = null, max = HISTORY_MAX } = {}) {
  const latest = new Map();
  for (const r of [...(records || [])].sort((a, b) => (a.ts || 0) - (b.ts || 0))) {
    if (!r?.sentenceHash || r.sentenceHash === skip || !Array.isArray(r.vec) || !r.vec.length) continue;
    latest.delete(r.sentenceHash); // 다시 넣어 최근 순서로
    latest.set(r.sentenceHash, { sentenceHash: r.sentenceHash, sentence: String(r.sentence ?? ''), vec: r.vec, expect: expectOf(r), ts: r.ts || 0 });
  }
  return [...latest.values()].reverse().slice(0, max).map(({ ts, ...h }) => h);
}

/**
 * 한 문장의 후보 순서(호버와 같은 규칙). exclude = 제보로 빠진 공통 노드(reportedNodes)
 * @returns {string[]} 후보 id(앞이 1위). 고정이 적용되면 고정 개념 하나
 */
export function rankFor({ q, sentence = '', sentenceHash, graph, vecs, records = [], retrieval = {}, exclude = new Set() }) {
  const topK = retrieval?.topK ?? 3;
  const list = retrieve(q, graph, vecs, {
    ...retrievalFor(retrieval, graph), topK: topK + 5, feedbackMemory: similarMemory(records, sentenceHash), aliasText: sentence
  }).filter(c => !exclude.has(c.id));
  return applyFeedback(list, records, sentenceHash, topK).candidates.map(c => c.id);
}

/**
 * try_fix: 조치를 사본에 적용한다. 아무것도 저장하지 않는다.
 * - record: 적용할 피드백 기록(pick). 부르는 쪽이 id·ts·sentenceHash·vec를 채운다
 * - overlay: 로그인일 때 내 오버레이(로그아웃이면 null). 있으면 background syncCorrections와 같이
 *   syncCorrectionExamples로 내 태그 예문을 맞춘다(내 노드 + 내 태그일 때만 바뀐다, 공통 태그·공통 그래프는 그대로)
 * @returns {{ records, overlay, graph, exampleChanged: boolean }}
 */
export function tryFix({ records = [], record, common, overlay = null, blockTerms = [], commonTagIds = new Set() }) {
  const next = addRecord(records, record);
  if (!overlay) return { records: next, overlay: null, graph: mergeGraphs(common, null), exampleChanged: false };
  const { overlay: ov, changed } = syncCorrectionExamples(overlay, next, mergeGraphs(common, overlay), { blockTerms, commonTagIds });
  return { records: next, overlay: ov, graph: mergeGraphs(common, ov), exampleChanged: changed };
}

/**
 * 조치 뒤 그래프에서 다시 임베딩할 항목(글이 바뀌었거나 새로 생긴 키). 예문이 붙으면 그 태그와 그 태그를 가진 노드 글이 바뀐다.
 * @returns {Array<{ key, text }>}
 */
export function changedItems(beforeGraph, afterGraph, retrieval = {}) {
  const before = new Map(embedItems(beforeGraph, retrieval).map(it => [it.key, it.text]));
  return embedItems(afterGraph, retrieval).filter(it => before.get(it.key) !== it.text);
}

// 벡터 조회표에 바뀐 항목을 덮어쓴 사본
export function patchVecs(vecs, items = [], vectors = []) {
  const out = new Map(vecs);
  items.forEach((it, i) => { if (Array.isArray(vectors[i])) out.set(it.key, vectors[i]); });
  return out;
}

/**
 * verify_history: 조치 전(before)·후(after)로 과거 문장의 1위를 비교한다.
 * - before/after: { graph, vecs, records }. 다시 검색할 문장은 before.records에서(그 문장 target.sentenceHash는 뺀다)
 * - target: { sentenceHash, sentence, vec, nodeId } 고정하려는 문장과 개념. vec가 있으면 조치 뒤 그 문장의 순위도 본다
 * @returns {{ checked, changed: Array<{ sentenceHash, sentence, from, to, lost, gained }>, lost, gained, targetRank: number|null, targetTop1: boolean|null }}
 *   lost: 맞던 문장(👍·고정한 개념이 1위였던 문장)이 조치 뒤 다른 개념으로 바뀐 수, gained: 반대(T-234)
 *   targetRank: 조치 뒤 그 문장 후보에서 고른 개념의 자리(1부터), 후보에 없으면 null(고정해도 적용되지 않는다)
 */
export function verifyHistory({ before, after, target = null, retrieval = {}, exclude = new Set(), max = HISTORY_MAX }) {
  const qs = historyQueries(before.records, { skip: target?.sentenceHash ?? null, max });
  const changed = [];
  for (const h of qs) {
    const base = { q: h.vec, sentence: h.sentence, sentenceHash: h.sentenceHash, retrieval, exclude };
    const from = rankFor({ ...base, ...before })[0] ?? null;
    const to = rankFor({ ...base, ...after })[0] ?? null;
    if (from !== to) changed.push({ sentenceHash: h.sentenceHash, sentence: h.sentence, from, to, lost: !!h.expect && from === h.expect, gained: !!h.expect && to === h.expect });
  }
  let targetRank = null, targetTop1 = null;
  if (target?.vec?.length && target.nodeId) {
    const ids = rankFor({ q: target.vec, sentence: target.sentence, sentenceHash: target.sentenceHash, retrieval, exclude, ...after });
    const i = ids.indexOf(target.nodeId);
    targetRank = i < 0 ? null : i + 1;
    targetTop1 = i === 0;
  }
  return { checked: qs.length, changed, lost: changed.filter(c => c.lost).length, gained: changed.filter(c => c.gained).length, targetRank, targetTop1 };
}

/**
 * 말풍선에 보일 회귀 확인 요약. kind: 'pin' | 'example'
 * note: 바뀌는 문장이 있으면 경고 한 줄(그중 맞던 문장 수 포함), 고른 개념이 그 문장 후보 밖이면 적용되지 않는다는 한 줄, 아니면 null
 * samples: 바뀌는 문장 예시(가린 문장, 앞 40자) + 라벨. 맞던 문장을 잃는 것부터
 * @returns {{ checked, changed: number, lost: number, targetRank, targetTop1, note: string|null, samples: Array<{ sentence, from, to }> }}
 */
export function impactSummary(result, { kind = 'pin', graph = null } = {}) {
  const label = id => (graph?.nodes || []).find(n => n.id === id)?.label || id || '없음';
  const n = result.changed.length;
  const lost = result.lost ?? result.changed.filter(c => c.lost).length;
  const what = kind === 'example' ? '이 예문이' : '이 고정이';
  let note = null;
  if (n) note = `${what} 다른 문장 ${n}개의 결과를 바꿔요.${lost ? ` 그중 ${lost}개는 잘 맞던 문장이에요.` : ''}`;
  else if (result.targetTop1 === false && result.targetRank === null) note = '이 문장의 검색 후보에 없는 개념이라 고정해도 결과가 바뀌지 않을 수 있어요.';
  return {
    checked: result.checked, changed: n, lost, targetRank: result.targetRank, targetTop1: result.targetTop1, note,
    samples: [...result.changed].sort((a, b) => (b.lost ? 1 : 0) - (a.lost ? 1 : 0)).slice(0, SAMPLE_MAX).map(c => ({ sentence: maskSentence(c.sentence).slice(0, 40), from: label(c.from), to: label(c.to) }))
  };
}

// 그 태그 examples 맨 뒤에 예문 하나를 붙인 그래프 사본(운영자 공통 태그 예문 승인·평가 도구용, T-234)
export function withExample(graph, tagId, text) {
  return { ...graph, tags: graph.tags.map(t => (t.id === tagId ? { ...t, examples: [...(t.examples || []), text] } : t)) };
}

/**
 * 예문 하나를 태그에 넣었을 때 정해진 문장들의 1위 변화(T-234, `/approve-corrections`·check:corrections --impact).
 * 피드백 기록 없이 호버와 같은 검색 규칙(rankFor, records 없음)으로 넣기 전·후 1위를 비교한다.
 * - queries: [{ sentence, vec, expect: string[]|null }] expect는 맞는 개념 목록(평가셋 expectNodes)
 * - embedPassages(texts) → 벡터. 바뀐 항목(그 태그와 그 태그를 가진 노드 글)만 임베딩한다
 * @returns {Promise<{ tagId, items, checked, changed: Array<{ sentence, from, to, lost, gained }>, lost, gained }>}
 */
export async function exampleImpact({ graph, vecs, tagId, text, queries = [], retrieval = {}, embedPassages }) {
  const g2 = withExample(graph, tagId, text);
  const items = changedItems(graph, g2, retrieval);
  const vs = items.length ? await embedPassages(items.map(it => it.text)) : [];
  const after = patchVecs(vecs, items, vs);
  const changed = [];
  queries.forEach((q, i) => {
    const base = { q: q.vec, sentence: q.sentence, sentenceHash: `q:${i}`, retrieval };
    const from = rankFor({ ...base, graph, vecs })[0] ?? null;
    const to = rankFor({ ...base, graph: g2, vecs: after })[0] ?? null;
    if (from === to) return;
    const ok = id => !!q.expect?.includes(id);
    changed.push({ sentence: q.sentence, from, to, lost: ok(from) && !ok(to), gained: !ok(from) && ok(to) });
  });
  return { tagId, items: items.length, checked: queries.length, changed, lost: changed.filter(c => c.lost).length, gained: changed.filter(c => c.gained).length };
}
