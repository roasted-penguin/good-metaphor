// 운영자용 교정 검사(T-131). 설정 "운영자용 교정 내보내기"로 받은 JSON을 평가셋·검증셋·홀드아웃·가드 문장과 대조한다.
//   node tools/check-corrections.mjs <내보낸.json> [--out <결과.json>]
// - 관심사별(T-157): 파일의 interest(없으면 메이플)로 그 관심사의 평가 문장·그래프를 쓴다. 모르는 관심사면 오류.
//   그 관심사 그래프에 없는 노드를 가리키는 후보는 뺀다(두 관심사가 한 파일에 섞이지 않게).
// - 예문 후보 중 평가 문장을 베낀 것(글자 3-gram 자카드 ≥ 0.5)은 rejected(copies-eval)로 옮긴다. 평가 문장을 예문으로 넣으면 평가가 무의미해진다.
// - 지금 금칙어 목록(blocklist.json)으로 한 번 더 거른다(내보낸 뒤 목록이 늘었을 수 있다).
// - 이미 평가 문장과 거의 같은(≥ 0.8) 평가·가드 후보, 지금 공통 예문(tags.json)과 ≥ 0.5인 평가·가드 후보는 뺀다.
// - 예문 후보이기도 한 평가·가드 후보에는 alsoExampleCandidate: true. 한 문장은 한 곳에만 넣는다.
// - 근거 검사 숨김 샘플(groundingSamples, T-146, 보내기 동의한 파일만)도 노드·금칙어로 거르고 이유별·오탐 표시 수를 출력한다.
// - --impact(T-234): 남은 예문 후보마다 그 태그에 넣었다고 치고, 모든 관심사(tags.json 공유)의 평가셋·검증셋·홀드아웃·가드 문장
//   1위가 몇 개 바뀌는지(정답 잃음·얻음, 가드 잃음) 한 줄씩. 기본은 실제 확장(크롬) 임베딩, --fallback이면 글자 n-gram(형식 확인용, 실제와 다름).
//   교정 진단(T-221)에서 예문 한 줄이 다른 문장 1위 20개를 바꾸고 정답 6개를 잃었다. 가드를 잃는 후보는 넣지 않는다.
// 확장은 tools/ 파일을 못 읽어서 이 대조는 여기서만 한다. 결과는 사람이 읽고 고른다(.claude/commands/approve-corrections.md).
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { filterEvalCopies, EXPORT_KIND } from '../extension/lib/corrections.js';
import { activeTerms } from '../extension/lib/blocklist.js';
import { filterGroundingSamples, summarizeGroundingSamples } from '../extension/lib/grounding-log.js';
import { DEFAULT_INTEREST, COMMON_INTERESTS, mergeGraphs, embedItems } from '../extension/lib/graph.js';
import { exampleImpact } from '../extension/lib/verify-history.js';
import { commonGraphPath, loadInterestGraph } from './load-graph.mjs';
import { interestEvalFiles } from './eval-lib.mjs';

const here = new URL('.', import.meta.url);
const readJson = u => JSON.parse(readFileSync(u, 'utf8'));

// 내보낸 파일의 관심사 id. interest가 없으면(T-157 이전 파일) 메이플, 모르는 id면 던진다
export function interestOf(exported) {
  const id = exported?.interest ?? DEFAULT_INTEREST;
  commonGraphPath(id); // 모르는 id면 "알 수 없는 관심사" 오류
  return id;
}

// 그 관심사의 평가셋 + (메이플만) 검증셋 + 홀드아웃 + 회귀 가드 문장(중복 없이). 파일 이름은 eval-lib interestEvalFiles(T-156)
export function evalSentencesFromDisk(interestId = DEFAULT_INTEREST) {
  commonGraphPath(interestId);
  const f = interestEvalFiles({ id: interestId });
  const caseFiles = interestId === DEFAULT_INTEREST
    ? [f.evalSet, 'eval-holdout.json', f.holdout] // 평가셋·검증셋·홀드아웃(T-150)
    : [f.evalSet, f.holdout];
  const cases = caseFiles.flatMap(n => readJson(new URL('./' + n, here))).map(c => c.sentence);
  return [...new Set([...cases, ...readJson(new URL('./' + f.guard, here))])];
}

/**
 * 그 관심사 그래프에 없는 노드를 가리키는 예문·평가·가드 후보를 뺀다. 받은 객체는 바꾸지 않는다.
 * @returns {{ out: object, dropped: number }}
 */
export function dropUnknownNodes(exported, graph) {
  const ids = new Set((graph?.nodes || []).map(n => n.id));
  let dropped = 0;
  const keep = (list, nodesOf) => (list || []).filter(c => {
    const ok = nodesOf(c).length > 0 && nodesOf(c).every(id => ids.has(id));
    if (!ok) dropped += 1;
    return ok;
  });
  const out = {
    ...exported,
    exampleCandidates: keep(exported.exampleCandidates, c => [c.nodeId].filter(Boolean)),
    evalCandidates: keep(exported.evalCandidates, c => c.expectNodes || []),
    guardCandidates: keep(exported.guardCandidates, c => c.expectNodes || [])
  };
  // 근거 검사 샘플(T-146)은 보내기 동의한 파일에만 있다. 없으면 만들지 않는다
  if (Array.isArray(exported.groundingSamples)) out.groundingSamples = keep(exported.groundingSamples, c => [c.nodeId].filter(Boolean));
  else delete out.groundingSamples;
  return { out, dropped };
}

// 근거 검사 숨김 샘플(T-146) 요약 줄: 전체·오탐 표시 수, 이유별 개수(이름순).
// 운영자는 이 샘플로 T-143·T-145 규칙(숫자 읽기·usedFact 대조)을 고칠지 판단한다
export function groundingSampleLines(samples) {
  if (!Array.isArray(samples)) return ['근거 검사 샘플 없음(보내기 동의가 꺼져 있었어요)'];
  const st = summarizeGroundingSamples(samples);
  return [
    `근거 검사 숨김 샘플 ${st.total}개 (오탐 표시 ${st.flagged}개)`,
    ...Object.keys(st.reasons).sort().map(r => `  ${r} ${st.reasons[r]}`)
  ];
}

// 지금 공통 태그 예문 전부(tags.json). 이미 예문인 문장을 평가·가드에 쓰지 않게 대조한다
export function commonExamplesFromDisk() {
  return readJson(new URL('../extension/data/common/tags.json', here)).tags.flatMap(t => t.examples || []);
}

/**
 * 회귀 확인에 쓸 문장(T-234): 그 관심사 평가셋(+메이플 검증셋)·홀드아웃의 { sentence, expect }, 가드 문장은 guard: true.
 * 가드 문장은 평가셋에서 expectNodes를 찾는다(없으면 expect null — 1위 변화만 센다)
 */
export function impactQueriesFromDisk(interestId = DEFAULT_INTEREST) {
  const f = interestEvalFiles({ id: interestId });
  const caseFiles = interestId === DEFAULT_INTEREST ? [f.evalSet, 'eval-holdout.json', f.holdout] : [f.evalSet, f.holdout];
  const byText = new Map();
  for (const c of caseFiles.flatMap(n => readJson(new URL('./' + n, here)))) if (!byText.has(c.sentence)) byText.set(c.sentence, { sentence: c.sentence, expect: c.expectNodes || null, guard: false });
  for (const g of readJson(new URL('./' + f.guard, here))) {
    const sentence = typeof g === 'string' ? g : g.sentence;
    const prev = byText.get(sentence);
    byText.set(sentence, { sentence, expect: prev?.expect || (typeof g === 'object' ? g.expectNodes : null) || null, guard: true });
  }
  return [...byText.values()];
}

/**
 * 예문 후보마다 관심사별 회귀(T-234). embed(texts, kind) → 벡터(문장은 'query', 그래프 글은 'passage').
 * sets: [{ interest, graph, queries }] (queries: impactQueriesFromDisk 모양)
 * @returns {Promise<Array<{ candidate, results: Array<{ interest, checked, changed, lost, gained, guardLost }> }>>}
 */
export async function correctionImpact({ candidates = [], sets = [], embed, retrieval = {} }) {
  const prepared = [];
  for (const s of sets) {
    const its = embedItems(s.graph, retrieval);
    const vs = await embed(its.map(it => it.text), 'passage');
    const qv = await embed(s.queries.map(q => q.sentence), 'query');
    prepared.push({ ...s, vecs: new Map(its.map((it, i) => [it.key, vs[i]])), queries: s.queries.map((q, i) => ({ ...q, vec: qv[i] })) });
  }
  const out = [];
  for (const c of candidates) {
    const results = [];
    for (const p of prepared) {
      if (!p.graph.tags.some(t => t.id === c.tagId)) continue;
      const r = await exampleImpact({ graph: p.graph, vecs: p.vecs, tagId: c.tagId, text: c.text, queries: p.queries, retrieval, embedPassages: t => embed(t, 'passage') });
      const guards = new Set(p.queries.filter(q => q.guard).map(q => q.sentence));
      results.push({ interest: p.interest, checked: r.checked, changed: r.changed.length, lost: r.lost, gained: r.gained, guardLost: r.changed.filter(x => x.lost && guards.has(x.sentence)).length, samples: r.changed.filter(x => x.lost).slice(0, 3).map(x => ({ sentence: x.sentence.slice(0, 40), from: x.from, to: x.to })) });
    }
    out.push({ candidate: c, results });
  }
  return out;
}

// 회귀 확인 보고 줄: 후보마다 한 줄 + 잃는 문장 예시. 가드를 잃으면 "넣지 않아요"
export function impactLines(impacts, { embedderLabel = '' } = {}) {
  const lines = [`회귀 확인(예문 후보 ${impacts.length}개${embedderLabel ? `, ${embedderLabel}` : ''}): 그 태그에 넣었다고 치고 평가·가드 문장 1위 변화`];
  for (const { candidate: c, results } of impacts) {
    const parts = results.map(r => `${r.interest} 변화 ${r.changed}/${r.checked}(정답 잃음 ${r.lost}·얻음 ${r.gained}${r.guardLost ? ` · 가드 잃음 ${r.guardLost}` : ''})`);
    const bad = results.some(r => r.guardLost) ? ' ✗ 가드를 잃어요 — 넣지 않아요' : results.some(r => r.lost) ? ' △ 정답을 잃어요' : '';
    lines.push(`  ${c.tagId} "${String(c.text).slice(0, 30)}${String(c.text).length > 30 ? '…' : ''}": ${parts.join(' · ') || '해당 관심사 없음'}${bad}`);
    for (const r of results) for (const s of r.samples || []) lines.push(`      잃음 ${r.interest} ${s.sentence}: ${s.from} → ${s.to}`);
  }
  return lines;
}

export function blockTermsFromDisk() {
  return activeTerms(readJson(new URL('../extension/data/common/blocklist.json', here)));
}

async function openEmbed(useFallback) {
  if (useFallback) {
    const { hashEmbed } = await import('../extension/lib/fallback-embed.js');
    return { label: '대체 임베더(Node, 실제와 다름)', embed: async texts => texts.map(t => hashEmbed(t)), close: async () => {} };
  }
  const { openBrowserEmbedder } = await import('./browser-embedder.mjs');
  const be = await openBrowserEmbedder();
  return { label: `실제 확장 ${be.embedderId}`, embed: (texts, kind) => be.embed(texts, kind), close: () => be.close() };
}

async function main(argv) {
  const outIdx = argv.indexOf('--out');
  const file = argv.find((a, i) => !a.startsWith("--") && (outIdx < 0 || i !== outIdx + 1));
  if (!file) {
    console.error('사용법: node tools/check-corrections.mjs <내보낸.json> [--out <결과.json>] [--impact [--fallback]]');
    process.exit(2);
  }
  const exported = JSON.parse(readFileSync(file, 'utf8'));
  if (exported?.kind !== EXPORT_KIND || exported.version !== 1) {
    console.error(`교정 내보내기 파일이 아니에요(kind=${exported?.kind}, version=${exported?.version}).`);
    process.exit(2);
  }
  let interest;
  try { interest = interestOf(exported); }
  catch (e) { console.error(e.message); process.exit(2); }
  const { out: known, dropped } = dropUnknownNodes(exported, loadInterestGraph(interest));
  // 결과 파일에는 interest를 늘 적는다(예전 파일도 메이플로 표시)
  const blockTerms = blockTermsFromDisk();
  const out = { ...filterEvalCopies(known, evalSentencesFromDisk(interest), { blockTerms, commonExamples: commonExamplesFromDisk() }), interest };
  // 근거 검사 샘플도 지금 금칙어 목록으로 한 번 더 거른다(T-146)
  if (Array.isArray(out.groundingSamples)) out.groundingSamples = filterGroundingSamples(out.groundingSamples, { blockTerms });
  console.log(`관심사: ${interest}${exported.interest ? '' : ' (interest 없는 예전 파일이라 메이플로 읽어요)'}`);
  if (dropped) console.log(`  주의: ${interest} 그래프에 없는 노드를 가리키는 후보 ${dropped}개를 뺐어요.`);
  const outFile = outIdx >= 0 ? argv[outIdx + 1] : file.replace(/\.json$/, '') + '.checked.json';
  writeFileSync(outFile, JSON.stringify(out, null, 2) + '\n');
  const n = (a, b) => `${a.length}개${a.length !== b.length ? ` (내보낸 ${b.length}개)` : ''}`;
  console.log(`예문 후보 ${n(out.exampleCandidates, exported.exampleCandidates)}, 평가셋 후보 ${n(out.evalCandidates, exported.evalCandidates)}, 가드 후보 ${n(out.guardCandidates, exported.guardCandidates)}`);
  for (const r of out.rejected) console.log(`  거름 ${r.tagId} ${r.reason} ${r.count}`);
  const both = [...out.evalCandidates, ...out.guardCandidates].filter(c => c.alsoExampleCandidate).length;
  if (both) console.log(`  주의: 예문 후보이기도 한 평가·가드 후보 ${both}개(alsoExampleCandidate). 한 문장은 예문이나 평가셋·가드 중 한 곳에만 넣어요.`);
  for (const line of groundingSampleLines(out.groundingSamples)) console.log(line);
  if (argv.includes('--impact') && out.exampleCandidates.length) {
    const admin = readJson(new URL('../extension/config/admin.json', here));
    const emb = await openEmbed(argv.includes('--fallback'));
    try {
      const sets = COMMON_INTERESTS.map(it => ({ interest: it.id, graph: mergeGraphs(loadInterestGraph(it.id), null), queries: impactQueriesFromDisk(it.id) }));
      const impacts = await correctionImpact({ candidates: out.exampleCandidates, sets, embed: emb.embed, retrieval: admin.retrieval });
      impacts.forEach((x, i) => { out.exampleCandidates[i] = { ...out.exampleCandidates[i], impact: x.results.map(({ samples, ...r }) => r) }; });
      for (const line of impactLines(impacts, { embedderLabel: emb.label })) console.log(line);
      writeFileSync(outFile, JSON.stringify(out, null, 2) + '\n');
    } finally { await emb.close(); }
  } else if (out.exampleCandidates.length) {
    console.log('회귀 확인은 --impact로(예문 후보마다 평가·가드 문장 1위 변화, 실제 크롬)');
  }
  console.log(`→ ${outFile}`);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) await main(process.argv.slice(2));
