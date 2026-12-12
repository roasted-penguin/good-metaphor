// 노드 파이프라인 T-253: 태그 적합성을 제공자 두 곳에 묻고 둘 다 yes일 때만 통과(엄격), 한쪽만 yes면 확인(tagFitSplit)
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { applyTagFit, BudgetError } from '../../tools/node-pipeline/tag-fit.mjs';
import { renderSheet, REASONS } from '../../tools/node-pipeline/check.mjs';

const tagsFile = JSON.parse(readFileSync(new URL('../../extension/data/common/tags.json', import.meta.url), 'utf8'));
const R = (id, tags, status = 'warn') => ({ status, fails: status === 'fail' ? ['number'] : [], warns: status === 'warn' ? ['aliasesReview'] : [], notes: [], node: { id, label: id, facts: ['가면 바뀐다.', '모으면 늘어난다.'], tags, sources: [] }, edges: [] });

// 가짜 판정 제공자: 후보 id별 표대로 답하고, 부른 후보를 calls에 남긴다. cached에 있는 후보는 has()가 true
const judge = (id, table, { calls = [], cached = [] } = {}) => ({
  id, model: `${id}-m`, calls,
  complete: async (system, user) => {
    const cid = user.match(/\[개념\] (\S+)/)[1];
    calls.push(cid);
    const v = table[cid];
    if (v instanceof Error) throw v;
    if (typeof v === 'string') return v;
    return JSON.stringify({ tags: Object.entries(v).map(([t, verdict]) => ({ id: t, verdict, reason: `${id} ${t} ${verdict}` })) });
  },
  has: (system, user) => cached.includes(user.match(/\[개념\] (\S+)/)[1])
});
const e429 = () => Object.assign(new Error('429'), { status: 429 });
const run = (results, judges) => applyTagFit(results, { judges, tags: tagsFile.tags });

test('두 제공자: 둘 다 yes면 yes, 둘 다 no면 뺌, 한쪽만 yes면 태그를 남기고 확인(tagFitSplit), 판정마다 제공자별 답을 남김', async () => {
  const results = [R('both', ['loss_risk']), R('mixed', ['loss_risk', 'prob_upgrade', 'random_reroll']), R('allSplit', ['time_window'])];
  const a = judge('gemini', { both: { loss_risk: 'yes' }, mixed: { loss_risk: 'yes', prob_upgrade: 'no', random_reroll: 'yes' }, allSplit: { time_window: 'yes' } });
  const b = judge('nvidia', { both: { loss_risk: 'yes' }, mixed: { loss_risk: 'yes', prob_upgrade: 'no', random_reroll: 'no' }, allSplit: { time_window: 'no' } });
  const stat = await run(results, [a, b]);
  assert.deepEqual(a.calls, ['both', 'mixed', 'allSplit']);
  assert.deepEqual(b.calls, ['both', 'mixed', 'allSplit'], '후보마다 두 제공자에 한 번씩');
  assert.deepEqual(stat, { asked: 3, yes: 2, no: 1, split: 2, failed: 0, pending: 0, single: 0 });
  const [both, mixed, allSplit] = results;
  assert.deepEqual(both.node.tags, ['loss_risk']);
  assert.ok(!both.warns.includes('tagFitSplit'));
  assert.deepEqual(both.tagFit.judges, [{ id: 'gemini', model: 'gemini-m' }, { id: 'nvidia', model: 'nvidia-m' }]);
  assert.deepEqual(mixed.node.tags, ['loss_risk', 'random_reroll'], '둘 다 no만 빼고 한쪽 yes는 남긴다');
  assert.ok(mixed.warns.includes('tagFitDropped') && mixed.warns.includes('tagFitSplit'));
  const rr = mixed.tagFit.verdicts.find(v => v.id === 'random_reroll');
  assert.equal(rr.verdict, 'split');
  assert.deepEqual(rr.by, [{ judge: 'gemini', verdict: 'yes', reason: 'gemini random_reroll yes' }, { judge: 'nvidia', verdict: 'no', reason: 'nvidia random_reroll no' }]);
  assert.equal(allSplit.status, 'warn', '모든 태그가 갈려도 실패가 아니라 확인');
  assert.deepEqual(allSplit.node.tags, ['time_window']);
  assert.ok(allSplit.warns.includes('tagFitSplit') && !allSplit.fails.includes('tagFitNone'));
});

test('통과 후보도 한쪽만 yes면 확인으로 내려가고, 둘 다 no면 실패(tagFitNone)', async () => {
  const results = [R('p', ['loss_risk'], 'pass'), R('n', ['loss_risk'], 'pass')];
  await run(results, [judge('a', { p: { loss_risk: 'yes' }, n: { loss_risk: 'no' } }), judge('b', { p: { loss_risk: 'no' }, n: { loss_risk: 'no' } })]);
  assert.equal(results[0].status, 'warn');
  assert.equal(results[1].status, 'fail');
  assert.ok(results[1].fails.includes('tagFitNone'));
});

test('한 제공자가 429면 다음 제공자로 두 곳을 채우고, 429 난 제공자는 그 뒤 후보에 묻지 않음', async () => {
  const a = judge('a', { x: e429() });
  const b = judge('b', { x: { loss_risk: 'yes' }, y: { loss_risk: 'yes' } });
  const c = judge('c', { x: { loss_risk: 'yes' }, y: { loss_risk: 'no' } });
  const results = [R('x', ['loss_risk']), R('y', ['loss_risk'])];
  const stat = await run(results, [a, b, c]);
  assert.deepEqual(a.calls, ['x'], '429면 그 제공자는 멈춤');
  assert.deepEqual([b.calls, c.calls], [['x', 'y'], ['x', 'y']]);
  assert.deepEqual(results[0].tagFit.judges.map(j => j.id), ['b', 'c']);
  assert.equal(results[0].tagFit.single, undefined);
  assert.equal(results[1].tagFit.verdicts[0].verdict, 'split');
  assert.equal(stat.single, 0);
});

test('한 제공자만 쓸 수 있으면 그 판정을 쓰고 "단일 제공자" 메모(사유 줄·시트에 보임)', async () => {
  const a = judge('gemini', { s: e429() });
  const b = judge('nvidia', { s: { loss_risk: 'no', prob_upgrade: 'yes' }, t: { loss_risk: 'yes' } });
  const results = [R('s', ['loss_risk', 'prob_upgrade']), R('t', ['loss_risk'])];
  const stat = await run(results, [a, b]);
  assert.equal(stat.single, 2);
  const [s, t] = results;
  assert.deepEqual(s.node.tags, ['prob_upgrade'], '한 곳 판정이면 그 no로 뺀다');
  assert.equal(s.tagFit.single, true);
  assert.match(s.tagFit.note, /단일 제공자\(nvidia\).*gemini 429/);
  assert.ok(s.notes.some(n => /태그 적합성 단일 제공자\(nvidia\)/.test(n)));
  assert.ok(!s.warns.includes('tagFitSplit'));
  assert.match(t.tagFit.note, /gemini 429/, '앞 후보에서 멈춘 제공자도 이유로 남김');
  const md = renderSheet({ interest: 'restaurant', batch: 1, results, pages: 1, generatedAt: 'T' });
  assert.match(md, /- 태그 적합성 loss_risk: no\(뺌\) — nvidia: nvidia loss_risk no/);
  assert.match(md, /- 태그 적합성 메모: 단일 제공자\(nvidia\)/);
});

test('제공자가 하나만 설정돼도 단일 제공자 메모, 아무도 못 답하면 tagFitPending(태그 그대로)', async () => {
  const one = [R('o', ['loss_risk'])];
  await run(one, [judge('groq', { o: { loss_risk: 'yes' } })]);
  assert.equal(one[0].tagFit.single, true);
  assert.match(one[0].tagFit.note, /단일 제공자\(groq\)/);

  let n = 0;
  const budget = { id: 'a', model: 'm', complete: async () => { n++; throw new BudgetError(); } };
  const rs = [R('p', ['loss_risk']), R('q', ['loss_risk'])];
  const stat = await run(rs, [budget, judge('b', { p: e429() })]);
  assert.equal(n, 1, '호출 상한이면 그 제공자는 멈춤');
  assert.deepEqual(rs.map(r => r.tagFit.status), ['pending', 'pending']);
  assert.deepEqual(rs[1].node.tags, ['loss_risk']);
  assert.ok(rs[1].warns.includes('tagFitPending'));
  assert.match(rs[0].tagFit.note, /호출 상한/);
  assert.match(rs[0].tagFit.note, /429/);
  assert.equal(stat.pending, 2);
});

test('캐시에 답이 있는 제공자를 먼저 써서 재실행 때 새 호출을 줄인다', async () => {
  const a = judge('a', { k: { loss_risk: 'yes' } });
  const b = judge('b', { k: { loss_risk: 'yes' } }, { cached: ['k'] });
  const c = judge('c', { k: { loss_risk: 'yes' } }, { cached: ['k'] });
  const results = [R('k', ['loss_risk'])];
  await run(results, [a, b, c]);
  assert.deepEqual([a.calls, b.calls, c.calls], [[], ['k'], ['k']], '캐시 둘이면 새 제공자는 안 부름');
  assert.deepEqual(results[0].tagFit.judges.map(j => j.id), ['b', 'c']);
});

test('한쪽 답 꼴이 틀리면 다음 제공자로, 한쪽이 빠뜨린 태그는 답 없음(tagFitPending)', async () => {
  const a = judge('a', { f: '아무 말', g: { loss_risk: 'yes' } });
  const b = judge('b', { f: { loss_risk: 'yes' }, g: { prob_upgrade: 'yes' } });
  const c = judge('c', { f: { loss_risk: 'yes' } });
  const results = [R('f', ['loss_risk']), R('g', ['loss_risk', 'prob_upgrade'])];
  await run(results, [a, b, c]);
  assert.deepEqual(results[0].tagFit.judges.map(j => j.id), ['b', 'c']);
  assert.deepEqual(a.calls, ['f', 'g'], '꼴 틀림은 멈추지 않음');
  const g = results[1];
  assert.deepEqual(g.tagFit.verdicts.map(v => v.verdict), ['unknown', 'unknown']);
  assert.ok(g.warns.includes('tagFitPending'));
  assert.deepEqual(g.node.tags, ['loss_risk', 'prob_upgrade']);
});

test('REASONS에 tagFitSplit 문구', () => {
  assert.match(REASONS.tagFitSplit, /한쪽만 yes/);
});
