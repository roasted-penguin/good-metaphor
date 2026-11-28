// 교정 진단 평가 도구(T-221). 가짜 LLM으로 확장과 같은 runDiagnose를 돌리고, 채점·회귀 확인 지표를 본다
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {
  validateDiagnoseSet, buildOrig, runDiagnoseCase, ruleCheck, scoreDiagnoseRow, buildDiagnoseJudgePrompt, parseDiagnoseJudge,
  syntheticHistory, measureImpact, summarizeDiagnose, diagnoseSummaryLines, diagnoseLogRow, caseKey, judgeKey, HISTORY_NODE
} from '../../tools/eval-diagnose-lib.mjs';
import { makeSearchGraph } from '../../tools/eval-followup-lib.mjs';
import { mergeGraphs, embedItems } from '../../extension/lib/graph.js';
import { DIAGNOSE_PROMPT_VERSION } from '../../extension/lib/agent-diagnose.js';
import { hashEmbed } from '../../extension/lib/fallback-embed.js';
import { loadInterestGraph } from '../../tools/load-graph.mjs';

const GRAPH = mergeGraphs(loadInterestGraph('maplestory'), null);
const ADMIN = JSON.parse(fs.readFileSync(new URL('../../extension/config/admin.json', import.meta.url)));
const RET = ADMIN.retrieval;
const VECS = new Map(embedItems(GRAPH, RET).map(it => [it.key, hashEmbed(it.text)]));
const searchGraph = makeSearchGraph({ graph: GRAPH, vecs: VECS, embedQuery: async t => hashEmbed(t), retrieval: RET });
const SET = JSON.parse(fs.readFileSync(new URL('../../tools/eval-diagnose.json', import.meta.url)));
const node = id => GRAPH.nodes.find(n => n.id === id);
const ITEM = {
  id: 't1', sentence: '레버리지는 이익과 손실을 모두 키워서 작은 가격 하락에도 원금을 잃을 수 있다.',
  orig: { meaning: '뜻', analogy: '메이플로 치면 메소 가치가 떨어지는 거예요.', nodeId: 'meso_inflation' },
  reason: 'forced', expectCause: ['structure', 'tag'], expect: 'node', expectNodes: ['starforce']
};
const J = o => JSON.stringify(o);
const scripted = replies => {
  const asked = [];
  const ask = async (system, user, opts) => { asked.push({ system, user, opts }); const r = replies[Math.min(asked.length - 1, replies.length - 1)]; return typeof r === 'function' ? r(user) : r; };
  return { ask, asked };
};

test('측정셋: 15문항 안팎, id 겹침 없음, 원인·노드·이유 칩이 알려진 값, 없음 문항과 tone·number·meaning·facts 문항 포함', () => {
  const items = validateDiagnoseSet(SET, GRAPH);
  assert.ok(items.length >= 12 && items.length <= 20);
  assert.ok(items.some(i => i.expect === 'none'));
  for (const c of ['structure', 'tone', 'number', 'meaning', 'facts', 'none']) assert.ok(items.some(i => i.expectCause?.includes(c)), c);
  assert.throws(() => validateDiagnoseSet({ items: [ITEM, ITEM] }), /겹쳐/);
  assert.throws(() => validateDiagnoseSet({ items: [{ ...ITEM, expectCause: ['지어냄'] }] }), /원인/);
  assert.throws(() => validateDiagnoseSet({ items: [{ ...ITEM, expectNodes: ['meso_inflation'] }] }), /👎한 개념/);
  assert.throws(() => validateDiagnoseSet({ items: [{ ...ITEM, expect: 'none' }] }), /none인데/);
});

test('buildOrig: 검색 상위 3에 👎한 개념이 없으면 맨 앞에 넣고, 확장 orig 모양(후보·근거·이유)을 만든다', () => {
  const q = hashEmbed(ITEM.sentence);
  const far = { ...ITEM, orig: { ...ITEM.orig, nodeId: 'beauty_room_cooldown' } };
  const o = buildOrig(far, { q, graph: GRAPH, vecs: VECS, retrieval: RET });
  assert.equal(o.candidates.length, 3);
  assert.equal(o.candidates[0].id, 'beauty_room_cooldown');
  assert.ok(o.origRank > 3);
  assert.deepEqual(o.evidence, { nodeId: 'beauty_room_cooldown', nodeLabel: node('beauty_room_cooldown').label });
  assert.equal(o.reason, 'forced');
  assert.deepEqual(o.grounding, { ok: true });
  assert.ok(o.candidates.every(c => typeof c.score === 'number' && 'tagSim' in c));
});

test('runDiagnoseCase → scoreDiagnoseRow: 도구로 사실을 읽고 새 개념으로 답하면 보임·원인 적중·기대 개념 적중·위반 없음', async () => {
  const SF = node('starforce');
  const { ask, asked } = scripted([
    J({ action: 'get_node_facts', args: { nodeId: 'starforce' } }),
    J({ final: { diagnosis: { cause: 'structure' }, answer: '메이플로 치면 스타포스 강화처럼 실패하면 손해가 커져요.', nodeId: 'starforce', usedFact: SF.facts[0] } })
  ]);
  const orig = buildOrig(ITEM, { q: hashEmbed(ITEM.sentence), graph: GRAPH, vecs: VECS, retrieval: RET });
  const row = await runDiagnoseCase({ item: ITEM, graph: GRAPH, orig, ask, searchGraph });
  assert.equal(asked.length, 2);
  assert.ok(asked[0].system.includes('왜 틀렸는지 진단'), '확장과 같은 진단 프롬프트');
  assert.ok(row.analogy.startsWith('메이플로 치면'));
  assert.deepEqual(row.foundIds, ['starforce']);
  const s = scoreDiagnoseRow(row, ITEM, GRAPH);
  assert.deepEqual([s.shown, s.cause, s.causeOk, s.expectOk, s.hit, s.violation, s.haeyoCode], [true, 'structure', true, true, true, null, true]);
});

test('scoreDiagnoseRow: 없음 기대는 비유 없이 cause none일 때만 맞고, 억지로 만들면 틀림. 오류 행은 모두 실패', () => {
  const item = { ...ITEM, expect: 'none', expectNodes: [], expectCause: ['none'] };
  const none = { analogy: '', evidence: null, rawFinal: { nodeId: null, answer: '' }, diagnosis: { cause: 'none' } };
  assert.equal(scoreDiagnoseRow(none, item).expectOk, true);
  assert.equal(scoreDiagnoseRow(none, item).causeOk, true);
  const forcedRow = { analogy: '메이플로 치면 무언가예요.', evidence: { nodeId: 'party' }, rawFinal: { nodeId: 'party' }, diagnosis: { cause: 'structure' } };
  assert.equal(scoreDiagnoseRow(forcedRow, item).expectOk, false);
  assert.equal(scoreDiagnoseRow({ error: 'x' }, ITEM).causeOk, false);
});

test('ruleCheck: 평가 도구가 다시 본다 — 후보·도구 밖 개념, 👎한 개념, facts에 없는 인용은 위반', () => {
  const SF = node('starforce');
  const base = { sentence: ITEM.sentence, downNodeId: 'meso_inflation', candidateIds: ['meso_inflation', 'meso'], foundIds: ['starforce'], analogy: '메이플로 치면 스타포스 같아요.', rawFinal: { usedFact: SF.facts[0] } };
  assert.equal(ruleCheck({ ...base, evidence: { nodeId: 'starforce' } }, GRAPH), null);
  assert.equal(ruleCheck({ ...base, evidence: { nodeId: 'cube' } }, GRAPH), 'rule1');
  assert.equal(ruleCheck({ ...base, evidence: { nodeId: 'meso_inflation' } }, GRAPH), 'excluded');
  assert.equal(ruleCheck({ ...base, evidence: { nodeId: 'starforce' }, rawFinal: { usedFact: '지어낸 사실 문장이에요' } }, GRAPH), 'grounding');
  assert.equal(ruleCheck({ ...base, analogy: '' }, GRAPH), null, '보이지 않은 답은 검사하지 않는다');
});

test('채점 프롬프트: 👎한 원래 비유·볼 수 있던 개념 사실(👎 개념 제외)·새 비유를 싣고, 응답 형식이 틀리면 null', () => {
  const row = { id: 't1', sentence: ITEM.sentence, downNodeId: 'meso_inflation', candidateIds: ['meso_inflation', 'starforce'], foundIds: [], analogy: '새 비유예요.', evidence: { nodeId: 'starforce' }, rawFinal: { usedFact: 'x' } };
  const p = buildDiagnoseJudgePrompt(row, GRAPH, ITEM);
  assert.ok(p.user.includes(ITEM.orig.analogy));
  assert.ok(p.user.includes('(starforce)'));
  assert.ok(!p.user.includes('(meso_inflation)\n'), '👎 개념 사실은 싣지 않는다');
  assert.deepEqual(parseDiagnoseJudge(J({ grounded: true, forced: false, better: 'better', acceptable: true, haeyo: true, reason: 'r' })), { grounded: true, forced: false, better: 'better', acceptable: true, haeyo: true, reason: 'r' });
  assert.equal(parseDiagnoseJudge(J({ grounded: true, better: 'maybe', acceptable: true, haeyo: true })), null);
  assert.equal(parseDiagnoseJudge('글자'), null);
});

test('measureImpact: 고정과 예문 흉내로 과거 문장 1위 변화·그 문장 순위를 잰다(흉내 기록은 후보를 바꾸지 않는다)', async () => {
  const history = syntheticHistory(['중앙은행이 돈을 많이 찍어내면 물가가 오르고 화폐 가치가 떨어진다.', '이 약은 한 번 먹으면 다음 복용까지 최소 4시간을 기다려야 한다.'].map(s => ({ sentence: s, vec: hashEmbed(s) })));
  assert.ok(history.every(h => h.nodeId === HISTORY_NODE && h.vote === 'down' && h.vec.length));
  const row = { sentence: ITEM.sentence, downNodeId: 'meso_inflation', analogy: '새 비유예요.', evidence: { nodeId: 'starforce' } };
  let embedded = 0;
  const im = await measureImpact({ row, graph: GRAPH, vecs: VECS, history, q: hashEmbed(ITEM.sentence), retrieval: RET, embedPassages: async texts => { embedded += texts.length; return texts.map(t => hashEmbed(t)); } });
  assert.equal(im.checked, 2);
  assert.ok(im.beforeRank >= 1);
  assert.equal(im.pin.targetTop1, im.beforeRank <= RET.topK + 5, '후보 8위 안이면 고정으로 1위');
  assert.ok(im.example.items > 1, '예문이 붙은 태그와 그 태그 노드 글이 바뀐다');
  assert.equal(embedded, im.example.items);
  assert.equal(await measureImpact({ row: { ...row, analogy: '' }, graph: GRAPH, vecs: VECS, history, q: [], retrieval: RET }), null);
});

test('syntheticHistory(T-234): upNodeId가 있으면 잘 맞던 문장 👍 기록, 고정은 검색을 바꾸지 않아 lost 0', async () => {
  const s1 = '중앙은행이 돈을 많이 찍어내면 물가가 오르고 화폐 가치가 떨어진다.';
  const history = syntheticHistory([{ sentence: s1, vec: hashEmbed(s1), upNodeId: 'meso_inflation' }, { sentence: 'x 문장', vec: hashEmbed('x 문장') }]);
  assert.deepEqual(history.map(h => [h.vote, h.nodeId]), [['up', 'meso_inflation'], ['down', HISTORY_NODE]]);
  const row = { sentence: ITEM.sentence, downNodeId: 'meso_inflation', analogy: '새 비유예요.', evidence: { nodeId: 'starforce' } };
  const im = await measureImpact({ row, graph: GRAPH, vecs: VECS, history, q: hashEmbed(ITEM.sentence), retrieval: RET });
  assert.equal(im.pin.lost, 0);
});

test('요약·로그 줄: 원인 분포, 보임, 위반, 채점, 회귀 확인 숫자', () => {
  const rows = [
    { id: 'a', expect: 'node', calls: 2, steps: 2, ms: 100, score: { shown: true, cause: 'structure', causeOk: true, expectOk: true, hit: true, violation: null, haeyoCode: true }, judge: { grounded: true, acceptable: true, better: 'better', forced: false, haeyo: true }, analogy: 'x', responses: [{ parsed: true }],
      impact: { checked: 40, beforeRank: 2, pin: { changed: [], targetRank: 1, targetTop1: true }, example: { changed: [{}, {}], targetRank: 1, targetTop1: true } } },
    { id: 'b', expect: 'none', calls: 1, steps: 1, ms: 50, score: { shown: false, cause: 'none', causeOk: true, expectOk: true, hit: null, violation: null, haeyoCode: null }, responses: [{ parsed: true }] },
    { id: 'c', expect: 'node', calls: 4, steps: 4, ms: 300, stop: 'verify', score: { shown: false, cause: 'tag', causeOk: false, expectOk: false, hit: false, violation: null, haeyoCode: null }, responses: [{ parsed: false }] }
  ];
  const s = summarizeDiagnose(rows);
  assert.deepEqual(s.cause, { ok: 2, n: 3 });
  assert.deepEqual(s.causes, { structure: 1, none: 1, tag: 1 });
  assert.equal(s.shown, 1);
  assert.deepEqual(s.expect, { node: { ok: 1, n: 2 }, none: { ok: 1, n: 1 } });
  assert.deepEqual(s.stops, { verify: 1 });
  assert.equal(s.impact.pinTop1, 1);
  assert.equal(s.impact.exChanged, 2);
  const lines = diagnoseSummaryLines(s).join('\n');
  assert.match(lines, /진단 원인 적중 2\/3/);
  assert.match(lines, /예문 흉내 뒤 1위 1\/1, 변화 2/);
  assert.match(diagnoseLogRow(s, { date: 'd', gen: ['groq/x'], judge: 'nvidia/y', embedder: 'e' }), /^\| d \| e \| 교정 진단 3 \|.*규칙 1 위반 0/);
  assert.notEqual(caseKey('g', 'e', ITEM), caseKey('g', 'e', { ...ITEM, orig: { ...ITEM.orig, analogy: '다른 비유' } }));
  assert.ok(caseKey('g', 'e', ITEM).includes(DIAGNOSE_PROMPT_VERSION), '프롬프트 판이 바뀌면 캐시를 다시 쓰지 않는다');
  assert.match(lines, /이유 칩: 칩과 다른 원인/);
  assert.match(judgeKey('j', { id: 'a', analogy: 'x', evidence: { nodeId: 'n' } }), /T-221/);
});
