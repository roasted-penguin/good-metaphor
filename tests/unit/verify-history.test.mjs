// 교정 진단 회귀 확인(T-221, ADR 0017 try_fix·verify_history): 과거 피드백 문장을 조치 전·후로 다시 검색
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  historyQueries, rankFor, tryFix, changedItems, patchVecs, verifyHistory, impactSummary, HISTORY_MAX, withExample, exampleImpact
} from '../../extension/lib/verify-history.js';
import { mergeGraphs } from '../../extension/lib/graph.js';

// 3차원 손 벡터로 결정적인 작은 그래프. 공통 태그 t_a·t_b, 공통 노드 a·b, 내 태그 u_t + 내 노드 u:c
const COMMON = {
  domain: '테스트', analogyPrefix: '테스트로 치면',
  tags: [{ id: 't_a', label: '가', desc: '가 구조' }, { id: 't_b', label: '나', desc: '나 구조' }],
  nodes: [
    { id: 'a', label: '에이', tags: ['t_a'], facts: ['에이 사실'] },
    { id: 'b', label: '비', tags: ['t_b'], facts: ['비 사실'] }
  ],
  edges: []
};
const OVERLAY = {
  tags: [{ id: 'u_t', label: '내 구조', desc: '내 태그', examples: [] }],
  nodes: [{ id: 'u:c', label: '내 개념', tags: ['u_t'], facts: ['내 사실'] }],
  edges: []
};
const RET = { topK: 3, directWeight: 0.45, tagWeight: 0.55, feedbackSim: 0.9, feedbackMax: 0.1 };
const VECS = new Map([
  ['tag:t_a', [1, 0, 0]], ['tag:t_b', [0, 1, 0]], ['tag:u_t', [0, 0, 1]],
  ['node:a', [1, 0, 0]], ['node:b', [0, 1, 0]], ['node:u:c', [0, 0, 1]]
]);
const G_OUT = mergeGraphs(COMMON, null);
const G_IN = mergeGraphs(COMMON, OVERLAY);

let seq = 0;
const rec = (hash, vec, over = {}) => ({ id: 'r' + ++seq, ts: ++seq, sentenceHash: hash, sentence: `문장 ${hash}`, nodeId: 'a', vote: 'down', vec, ...over });

test('historyQueries: 문장마다 벡터 있는 최근 기록 하나, 최근 것부터, 그 문장(skip)·벡터 없는 기록은 뺀다', () => {
  const recs = [
    rec('h1', [1, 0, 0]),
    rec('h2', [0, 1, 0]),
    rec('h1', [0.9, 0.1, 0]),
    rec('h3', null, { vote: 'up' }),
    rec('h4', [0, 0, 1])
  ];
  const qs = historyQueries(recs, { skip: 'h4' });
  assert.deepEqual(qs.map(q => q.sentenceHash), ['h1', 'h2']);
  assert.deepEqual(qs[0].vec, [0.9, 0.1, 0], '같은 문장은 나중 기록의 벡터');
  assert.equal(historyQueries(recs, { max: 1 }).length, 1);
  assert.equal(HISTORY_MAX, 200);
  assert.deepEqual(historyQueries(null), []);
});

test('rankFor: 호버와 같은 규칙 — 검색 순서, 그 문장 👎는 빼고, 고정은 고정 개념 하나, 제보 노드(exclude)는 뺀다', () => {
  const q = [0.9, 0.3, 0.1];
  const base = { q, sentenceHash: 'h', graph: G_OUT, vecs: VECS, retrieval: RET };
  assert.deepEqual(rankFor(base), ['a', 'b']);
  assert.deepEqual(rankFor({ ...base, records: [rec('h', q, { vote: 'down', nodeId: 'a' })] }), ['b']);
  assert.deepEqual(rankFor({ ...base, records: [rec('h', q, { vote: 'pick', pickedNodeId: 'b' })] }), ['b']);
  assert.deepEqual(rankFor({ ...base, exclude: new Set(['a']) }), ['b']);
});

test('verifyHistory(고정): 비슷한 문장(코사인 ≥ 0.9)은 고정 가점으로 1위가 바뀌고, 다른 문장은 그대로. 그 문장은 고른 개념이 1위', () => {
  const target = { sentenceHash: 'T', sentence: '대상 문장', vec: [0.70, 0.71, 0], nodeId: 'b' };
  // near: 대상과 거의 같은 벡터(a가 근소하게 1위) → 고정 b의 비슷한 문장 가점(+0.1 근처)으로 b가 1위
  const near = rec('near', [0.715, 0.70, 0], { vote: 'down', nodeId: 'u:c' });
  // far: 대상과 멀다(a가 확실히 1위) → 그대로
  const far = rec('far', [1, 0.05, 0], { vote: 'down', nodeId: 'u:c' });
  const records = [near, far];
  const pick = { id: 'p', ts: 999, sentenceHash: 'T', sentence: target.sentence, nodeId: 'a', vote: 'pick', pickedNodeId: 'b', vec: target.vec };
  const fix = tryFix({ records, record: pick, common: COMMON });
  assert.equal(fix.exampleChanged, false, '로그아웃이면 예문 없음');
  assert.equal(records.length, 2, '입력 기록은 그대로(사본에 적용)');
  const r = verifyHistory({ before: { graph: G_OUT, vecs: VECS, records }, after: { graph: fix.graph, vecs: VECS, records: fix.records }, target, retrieval: RET });
  assert.equal(r.checked, 2);
  assert.deepEqual(r.changed.map(c => [c.sentenceHash, c.from, c.to]), [['near', 'a', 'b']]);
  assert.equal(r.targetRank, 1);
  assert.equal(r.targetTop1, true);
});

test('verifyHistory: 고른 개념이 그 문장 후보(topK + 5) 밖이면 targetRank null — 고정해도 적용되지 않는다', () => {
  // 노드 9개 그래프에서 z는 질의와 반대 방향이라 후보 8개 밖
  const many = { ...COMMON, nodes: [...Array.from({ length: 8 }, (_, i) => ({ id: 'n' + i, label: 'n' + i, tags: ['t_a'], facts: ['f'] })), { id: 'z', label: 'z', tags: ['t_b'], facts: ['f'] }] };
  const g = mergeGraphs(many, null);
  const vecs = new Map([['tag:t_a', [1, 0, 0]], ['tag:t_b', [-1, 0, 0]], ...g.nodes.map(n => [`node:${n.id}`, n.id === 'z' ? [-1, 0, 0] : [1, 0.01 * n.id.length, 0]])]);
  const target = { sentenceHash: 'T', sentence: 's', vec: [1, 0, 0], nodeId: 'z' };
  const pick = { id: 'p', ts: 1, sentenceHash: 'T', vote: 'pick', pickedNodeId: 'z', vec: target.vec };
  const fix = tryFix({ records: [], record: pick, common: many });
  const r = verifyHistory({ before: { graph: g, vecs, records: [] }, after: { graph: fix.graph, vecs, records: fix.records }, target, retrieval: RET });
  assert.equal(r.targetRank, null);
  assert.equal(r.targetTop1, false);
  assert.match(impactSummary(r).note, /검색 후보에 없는 개념/);
});

test('tryFix(예문): 로그인 + 내 노드 + 내 태그면 가린 문장이 내 태그 examples에 붙고, changedItems가 태그와 그 태그 노드 글을 고른다', () => {
  const sentence = '매일 2026번씩 같은 루틴을 반복하면 몰입이 길어진다.';
  const pick = { id: 'p', ts: 5, sentenceHash: 'T', sentence, nodeId: 'a', vote: 'pick', pickedNodeId: 'u:c', pickedTagId: 'u_t' };
  const fix = tryFix({ records: [], record: pick, common: COMMON, overlay: OVERLAY, commonTagIds: new Set(['t_a', 't_b']) });
  assert.equal(fix.exampleChanged, true);
  assert.deepEqual(fix.graph.tags.find(t => t.id === 'u_t').examples, ['매일 [숫자]번씩 같은 루틴을 반복하면 몰입이 길어진다.']);
  assert.deepEqual(OVERLAY.tags[0].examples, [], '입력 오버레이는 그대로');
  assert.deepEqual(changedItems(G_IN, fix.graph, RET).map(it => it.key).sort(), ['node:u:c', 'tag:u_t']);
  // 공통 노드 고정은 예문을 만들지 않는다(운영자 큐로만)
  const common = tryFix({ records: [], record: { ...pick, pickedNodeId: 'b', pickedTagId: 't_b' }, common: COMMON, overlay: OVERLAY, commonTagIds: new Set(['t_a', 't_b']) });
  assert.equal(common.exampleChanged, false);
  assert.deepEqual(changedItems(G_IN, common.graph, RET), []);
});

test('verifyHistory(예문): 바뀐 태그 벡터로 다른 문장 1위가 바뀌면 센다. patchVecs는 원본을 바꾸지 않는다', () => {
  const other = rec('o', [0.6, 0, 0.5], { vote: 'down', nodeId: 'b' }); // 지금은 a가 1위
  const records = [other];
  const pick = { id: 'p', ts: 999, sentenceHash: 'T', sentence: '내 루틴 문장이 충분히 길어요.', nodeId: 'a', vote: 'pick', pickedNodeId: 'u:c', pickedTagId: 'u_t', vec: [0, 0, 1] };
  const fix = tryFix({ records, record: pick, common: COMMON, overlay: OVERLAY, commonTagIds: new Set(['t_a', 't_b']) });
  const items = changedItems(G_IN, fix.graph, RET);
  // 예문이 붙은 태그·노드 글을 "다시 임베딩"한 결과를 흉내: other 문장 쪽으로 기운다
  const vecs2 = patchVecs(VECS, items, items.map(() => [0.6, 0, 0.6]));
  assert.deepEqual(VECS.get('tag:u_t'), [0, 0, 1]);
  const r = verifyHistory({ before: { graph: G_IN, vecs: VECS, records }, after: { graph: fix.graph, vecs: vecs2, records: fix.records }, target: { ...pick, nodeId: 'u:c' }, retrieval: RET });
  assert.deepEqual(r.changed.map(c => [c.from, c.to]), [['a', 'u:c']]);
  const s = impactSummary(r, { kind: 'example', graph: fix.graph });
  assert.equal(s.note, '이 예문이 다른 문장 1개의 결과를 바꿔요.');
  assert.deepEqual(s.samples, [{ sentence: '문장 o', from: '에이', to: '내 개념' }]);
});

test('impactSummary: 바뀌는 문장이 없고 고른 개념이 후보 안이면 note 없음, 고정 문구는 해요체', () => {
  assert.equal(impactSummary({ checked: 3, changed: [], targetRank: 2, targetTop1: false }).note, null);
  assert.equal(impactSummary({ checked: 0, changed: [], targetRank: null, targetTop1: null }).note, null, '대상 순위를 안 쟀으면 말하지 않는다');
  const s = impactSummary({ checked: 5, changed: [{ sentence: '메일 a@b.com 으로 1234567 보냄', from: 'a', to: null }, {}, {}, {}], targetRank: 1, targetTop1: true });
  assert.equal(s.note, '이 고정이 다른 문장 4개의 결과를 바꿔요.');
  assert.equal(s.samples.length, 3);
  assert.equal(s.samples[0].sentence, '메일 [메일] 으로 [숫자] 보냄', '예시 문장은 가린다');
  assert.equal(s.samples[0].to, '없음');
  assert.match(s.note, /요\.$/);
});

test('historyQueries·verifyHistory(T-234): 👍(벡터 있음)·고정 기록은 맞는 개념(expect)이 있고, 그 문장이 1위를 잃으면 lost', () => {
  const up = rec('u', [0.6, 0, 0.5], { vote: 'up', nodeId: 'a' }); // 지금 a가 1위(👍한 개념)
  const pk = rec('p', [0.6, 0, 0.5], { vote: 'pick', pickedNodeId: 'b' });
  const dn = rec('d', [0, 1, 0], { vote: 'down', nodeId: 'b' });
  const qs = historyQueries([up, pk, dn]);
  assert.deepEqual(Object.fromEntries(qs.map(q => [q.sentenceHash, q.expect])), { u: 'a', p: 'b', d: null });
  // 예문이 붙어 u:c가 그 문장 쪽으로 기운다 → 👍 문장이 a를 잃는다
  const fix = tryFix({ records: [up], record: { id: 'x', ts: 999, sentenceHash: 'T', sentence: '내 루틴 문장이 충분히 길어요.', vote: 'pick', pickedNodeId: 'u:c', pickedTagId: 'u_t', vec: [0, 0, 1] }, common: COMMON, overlay: OVERLAY, commonTagIds: new Set(['t_a', 't_b']) });
  const items = changedItems(G_IN, fix.graph, RET);
  const r = verifyHistory({ before: { graph: G_IN, vecs: VECS, records: [up] }, after: { graph: fix.graph, vecs: patchVecs(VECS, items, items.map(() => [0.6, 0, 0.6])), records: fix.records }, retrieval: RET });
  assert.deepEqual(r.changed.map(c => [c.from, c.to, c.lost]), [['a', 'u:c', true]]);
  assert.equal(r.lost, 1);
  assert.equal(impactSummary(r, { kind: 'example' }).note, '이 예문이 다른 문장 1개의 결과를 바꿔요. 그중 1개는 잘 맞던 문장이에요.');
  assert.equal(impactSummary(r, { kind: 'example' }).lost, 1);
});

test('exampleImpact(T-234): 태그에 예문을 넣었다고 치고 문장들 1위 변화·정답 잃음/얻음, 바뀐 항목만 임베딩', async () => {
  const g2 = withExample(G_OUT, 't_b', '새 예문');
  assert.deepEqual(g2.tags.find(t => t.id === 't_b').examples, ['새 예문']);
  assert.equal(G_OUT.tags.find(t => t.id === 't_b').examples, undefined, '원본은 그대로');
  const queries = [
    { sentence: '가', vec: [1, 0.4, 0], expect: ['a'] },   // a가 1위 → 예문 뒤 b로 → 잃음
    { sentence: '나', vec: [0.9, 0.5, 0], expect: ['b'] }, // a 1위 → b로 → 얻음
    { sentence: '다', vec: [0, 1, 0], expect: ['b'] }      // b 그대로
  ];
  let embedded = 0;
  const r = await exampleImpact({ graph: G_OUT, vecs: VECS, tagId: 't_b', text: '새 예문', queries, retrieval: RET, embedPassages: async t => { embedded += t.length; return t.map(() => [0.8, 0.6, 0]); } });
  assert.equal(r.items, embedded);
  assert.equal(r.checked, 3);
  assert.deepEqual(r.changed.map(c => [c.sentence, c.from, c.to, c.lost, c.gained]), [['가', 'a', 'b', true, false], ['나', 'a', 'b', false, true]]);
  assert.equal(r.lost, 1);
  assert.equal(r.gained, 1);
});
