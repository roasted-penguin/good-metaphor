// 서버 점수 순위(T-183, server/app/rescore.py)와 브라우저 retrieve()가 같은 답을 내는지 보는 공용 기준 파일.
// 이 테스트가 retrieval.js·graph.js로 기대값을 계산해 server/tests/fixtures/rescore_parity.json과 비교하고,
// 서버 pytest(test_rescore.py)가 같은 파일의 입력으로 파이썬 결과를 비교한다.
// 입력(장난감 그래프·벡터·별칭 스냅숏)은 파일 안에 있어 공통 그래프가 바뀌어도 다시 만들 필요가 없다.
// retrieval.js 점수식을 바꿨다면: RESCORE_PARITY_WRITE=1 node --test tests/unit/rescore-parity.test.mjs → 서버 rescore.py도 같이 고친다
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { retrieve, aliasMatch, mapleCue, retrievalFor } from '../../extension/lib/retrieval.js';
import { embedItems } from '../../extension/lib/graph.js';

const FIXTURE = fileURLToPath(new URL('../../server/tests/fixtures/rescore_parity.json', import.meta.url));
const read = p => JSON.parse(readFileSync(fileURLToPath(new URL(p, import.meta.url)), 'utf8'));

// 결정적 의사난수(LCG)로 6차원 벡터
function rng(seed) {
  let s = seed >>> 0;
  return () => ((s = (Math.imul(s, 1664525) + 1013904223) >>> 0) / 2 ** 32) * 2 - 1;
}
const vec = (r, d = 6) => Array.from({ length: d }, () => +r().toFixed(6));

function buildInputs() {
  const graph = {
    cueWords: ['메소', '스타포스'],
    tagPenalty: { econ: 0.05 },
    tags: [
      { id: 'cap', label: '주기 상한', desc: '정해진 기간마다 횟수가 묶인다', examples: ['API 분당 요청 상한', '하루 인출 한도'] },
      { id: 'risk', label: '손실 위험', desc: '시도하면 잃을 수 있다', examples: ['레버리지 투자'] },
      { id: 'econ', label: '시장 가격', desc: '수요와 공급으로 값이 정해진다' }
    ],
    nodes: [
      { id: 'boss', label: '주간 보스', facts: ['주마다 한 번'], tags: ['cap'], source: 'common', aliases: ['주보'] },
      { id: 'star', label: '스타포스', facts: ['실패하면 파괴될 수 있다'], tags: ['risk'], source: 'common', aliases: ['프텍'], weakAliases: ['펑'] },
      { id: 'auction', label: '경매장', facts: ['시세로 거래'], tags: ['econ', 'cap'], source: 'common', weakAliases: ['세금'] },
      { id: 'symbol', label: '아케인 심볼', facts: ['하루 획득 상한'], tags: ['cap', 'risk'], source: 'common' },
      { id: 'mule', label: '부캐', facts: ['캐릭터 여럿'], tags: [], source: 'common', aliases: ['부캐'] }
    ],
    edges: []
  };
  const r = rng(183);
  const vecs = {};
  for (const t of graph.tags) vecs['tag:' + t.id] = vec(r);
  vecs['tag:cap#1'] = vec(r); vecs['tag:cap#2'] = vec(r); vecs['tag:risk#1'] = vec(r);
  for (const n of graph.nodes) vecs['node:' + n.id] = vec(r);
  delete vecs['node:mule']; // 벡터 없는 노드(직접 유사도 0)
  const settings = {
    browser: { directWeight: 0.45, tagWeight: 0.55, tagPenalty: { econ: 0.02, risk: 0.01 }, aliasBoost: 0.08 },
    top2: { directWeight: 0.3, tagWeight: 0.7, tagAgg: 'top2mean', tagPenalty: {}, aliasBoost: 0.05 },
    directOnly: { directWeight: 1, tagWeight: 0 }
  };
  const queries = [
    { q: vec(r), aliasText: '' },
    { q: vec(r), aliasText: '주보 돌고 왔다' },
    { q: vec(r), aliasText: '메소가 부족해서 세금이 아깝다' },
    { q: vec(r), aliasText: '세금 신고 기간이다' },
    { q: vec(r), aliasText: '스타포스하다가 펑 났다', pool: ['star', 'auction', 'mule'] },
    { q: vec(r), aliasText: '셔틀주보는 아니다' },
    { q: [0, 0, 0, 0, 0, 0], aliasText: '(부캐)' }
  ];
  return { graph, vecs, settings, queries };
}

function expected({ graph, vecs, settings, queries }) {
  const vmap = new Map(Object.entries(vecs));
  const cases = [];
  for (const [name, s] of Object.entries(settings)) {
    const opts = retrievalFor(s, graph);
    for (const [qi, { q, aliasText, pool }] of queries.entries()) {
      const g = pool ? { ...graph, nodes: graph.nodes.filter(n => pool.includes(n.id)) } : graph;
      // 순위 전체를 받는다. 점수는 retrieve가 4자리로 반올림한 값이라 서버 쪽은 오차 1e-4 안에서 비교한다
      const out = retrieve(q, g, vmap, { ...opts, topK: 99, aliasText });
      cases.push({ setting: name, query: qi, ranked: out.map(c => ({ id: c.id, score: c.score, direct: c.direct, tag: c.tag?.id ?? null, tagSim: c.tag?.sim ?? 0 })) });
    }
  }
  return cases;
}

// 실제 공통 그래프의 별칭·단서 스냅숏(파일에 고정)과 평가 문장들로 별칭 가산 대상이 같은지 본다
function aliasSnapshot() {
  const g = read('../../extension/data/common/maplestory.json');
  return {
    cueWords: g.cueWords,
    nodes: g.nodes.filter(n => n.aliases?.length || n.weakAliases?.length)
      .map(n => ({ id: n.id, ...(n.aliases ? { aliases: n.aliases } : {}), ...(n.weakAliases ? { weakAliases: n.weakAliases } : {}) }))
  };
}
function aliasSentences() {
  const s = [...read('../../tools/eval-set.json'), ...read('../../tools/eval-unseen.json')].map(c => c.sentence);
  return [...s, '재획하고 잠', '메소포타미아 문명', '메소에서는 세금이 붙는다', '샤이닝스타 축제', '"펑"', '스타포스했다가 펑', 'ＨＥＸＡ 강화'];
}
function aliasExpected(snap, sentences) {
  return sentences.map(t => ({
    sentence: t,
    cue: mapleCue(t, snap),
    boosted: snap.nodes.filter(n => aliasMatch(t, n.aliases) || (aliasMatch(t, n.weakAliases) && mapleCue(t, snap))).map(n => n.id)
  }));
}

function textsExpected(graph) {
  return {
    joined: embedItems(graph, {}).map(it => [it.key, it.text]),
    max: embedItems(graph, { tagVectorMode: 'max', nodeTextMode: 'desc' }).map(it => [it.key, it.text])
  };
}

function build(prevAlias) {
  const inputs = buildInputs();
  // 별칭 스냅숏은 처음 만들 때만 그래프에서 뜬다(그래프가 바뀌어도 기준 파일은 그대로)
  const alias = prevAlias || { snapshot: aliasSnapshot(), sentences: aliasSentences() };
  return {
    note: 'tests/unit/rescore-parity.test.mjs가 만든다. 손으로 고치지 않는다(T-183)',
    ...inputs,
    cases: expected(inputs),
    alias: { ...alias, expected: aliasExpected(alias.snapshot, alias.sentences) },
    texts: textsExpected(inputs.graph)
  };
}

test('서버 점수 순위 기준 파일이 지금 retrieval.js·graph.js 결과와 같다', () => {
  let prev = null;
  try { prev = JSON.parse(readFileSync(FIXTURE, 'utf8')); } catch { /* 처음 */ }
  const fresh = build(prev?.alias ? { snapshot: prev.alias.snapshot, sentences: prev.alias.sentences } : null);
  if (process.env.RESCORE_PARITY_WRITE === '1' || !prev) {
    writeFileSync(FIXTURE, JSON.stringify(fresh, null, 1) + '\n');
    if (!prev) return;
  }
  assert.deepEqual(prev, JSON.parse(JSON.stringify(fresh)),
    'retrieval.js 점수식이 바뀌었어요. RESCORE_PARITY_WRITE=1로 다시 만들고 server/app/rescore.py도 맞춰 주세요');
});

test('기준 파일의 경우들이 실제로 서로 다른 순위를 덮는다(별칭·감점·top2·pool)', () => {
  const f = JSON.parse(readFileSync(FIXTURE, 'utf8'));
  const tops = new Set(f.cases.map(c => c.ranked[0]?.id));
  assert.ok(tops.size >= 3, `1위가 너무 한쪽: ${[...tops]}`);
  assert.ok(f.alias.expected.some(e => e.boosted.length), '별칭 가산 문장이 하나는 있어야 해요');
  assert.ok(f.alias.expected.some(e => !e.cue), '단서 없는 문장도 있어야 해요');
});
