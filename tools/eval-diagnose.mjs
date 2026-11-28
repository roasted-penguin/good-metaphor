// 👎 교정 진단 평가(T-221, ADR 0017 에이전트 3). tools/eval-diagnose.json 문항마다
//   1) 그 문장의 검색 상위 후보 + 측정셋의 👎한 결과로 확장과 같은 orig(agent:diagnose 입력)를 만들고
//   2) 확장과 같은 진단 루프(runDiagnose, agent-diagnose.js)를 agent.providerOrder 체인으로 돈 뒤
//   3) 보인 새 비유마다 회귀 확인(verify_history): 그 개념을 고정했을 때와 그 태그에 예문으로 넣었다고 칠 때
//      과거 문장(가드 문장을 과거 피드백 기록으로 흉내) 1위가 몇 개 바뀌는지, 그 문장에서 고른 개념이 1위가 되는지
//   4) --judge 면 생성과 다른 계열 모델이 새 비유를 채점한다(받아들일 만함·원래보다 나음·근거·억지·해요체).
// 코드로 재는 지표: 진단 원인 적중, 새 비유 보임, 기대 개념 적중, "없음" 지킴, 규칙 1·근거 위반(평가 도구가 다시 검사, 0이어야 함), 호출·단계·지연.
// 사용법 (프로젝트 루트에서, 키는 환경변수 <ID>_API_KEY 에서만 읽는다):
//   npm run eval:diagnose                                  # admin.json fallbackChain 중 키 있는 제공자를 agent.providerOrder로
//   npm run eval:diagnose -- --judge --judge-provider gemini   # + 채점(기본 nvidia). 채점 계열은 생성 체인에서 빠진다
//   npm run eval:diagnose -- --provider nvidia             # 생성 제공자 강제
//   npm run eval:diagnose -- --only dg09,dg10              # 그 문항만(한도로 끊긴 문항 다시)
//   npm run eval:diagnose -- --limit 3 --max-calls 12      # 앞 3문항, 생성 호출 상한 12(진단 1회 최대 4회라 넘길 문항 앞에서 멈춤)
//   npm run eval:diagnose -- --fallback                    # 크롬 없이 글자 n-gram 대체 임베더(형식 확인용, 검색 품질은 실제와 다름)
//   npm run eval:diagnose -- --impact-only                 # LLM 없이 회귀 확인만: 새 비유 대신 각 문항 expectNodes 첫 개념을 고정했다고 친다
//   npm run eval:diagnose -- --judge --from .tmp/eval-diagnose-2026-11-29.json   # 저장된 결과만 다시 채점
// Actions: eval 워크플로 입력 diagnose_args(예 "--judge --max-calls 60")로 실제 키·실제 크롬에서 돈다. 결과는 아티팩트 eval-diagnose.
// 결과: .tmp/eval-diagnose-<날짜>.json, 캐시: .tmp/eval-diagnose-cache.json (커밋 안 함). 키는 남기지 않는다.
import fs from 'node:fs';
import { mergeGraphs, embedItems } from '../extension/lib/graph.js';
import { loadCommonGraphFromDisk } from './load-graph.mjs';
import { PROVIDERS, complete } from '../extension/lib/providers.js';
import { buildChain, completeWithFallback, reorderChain } from '../extension/lib/fallback.js';
import { providerFor } from '../extension/lib/config.js';
import { hashEmbed } from '../extension/lib/fallback-embed.js';
import { retrieve, retrievalFor } from '../extension/lib/retrieval.js';
import { DIAGNOSE_MAX_CALLS } from '../extension/lib/agent-diagnose.js';
import { modelKey, parseLimit } from './eval-gen-lib.mjs';
import { makeSearchGraph, withoutFamily, familyOf } from './eval-followup-lib.mjs';
import {
  validateDiagnoseSet, buildOrig, runDiagnoseCase, scoreDiagnoseRow, buildDiagnoseJudgePrompt, parseDiagnoseJudge,
  syntheticHistory, measureImpact, summarizeDiagnose, diagnoseSummaryLines, diagnoseLogRow, caseKey, judgeKey
} from './eval-diagnose-lib.mjs';

const here = new URL('.', import.meta.url);
const admin = JSON.parse(fs.readFileSync(new URL('../extension/config/admin.json', here)));
const blocklist = JSON.parse(fs.readFileSync(new URL('../extension/data/common/blocklist.json', here))).terms;
const graph = mergeGraphs(loadCommonGraphFromDisk(), null);
const items = validateDiagnoseSet(JSON.parse(fs.readFileSync(new URL('./eval-diagnose.json', here))), graph);
const guard = JSON.parse(fs.readFileSync(new URL('./eval-guard.json', here)));
const evalSet = JSON.parse(fs.readFileSync(new URL('./eval-set.json', here)));
const guardSentences = (Array.isArray(guard) ? guard : guard.items || guard.sentences || []).map(g => (typeof g === 'string' ? g : g.sentence)).filter(Boolean);

const argAfter = flag => { const i = process.argv.indexOf(flag); return i > 0 ? process.argv[i + 1] : null; };
const has = flag => process.argv.includes(flag);
const doJudge = has('--judge');
const useFallback = has('--fallback');
const impactOnly = has('--impact-only');
const fresh = has('--fresh');
const rpm = Number(argAfter('--rpm')) || 10;
const maxCalls = Number(argAfter('--max-calls')) || Infinity;
const forced = argAfter('--provider');
const fromFile = argAfter('--from');
const today = new Date().toLocaleDateString('sv-SE');
const outFile = new URL(`../.tmp/eval-diagnose-${today}${impactOnly ? '-impact' : ''}.json`, here);
const cacheFile = new URL('../.tmp/eval-diagnose-cache.json', here);

const envKeys = Object.fromEntries(Object.keys(PROVIDERS).map(id => [id, process.env[`${id.toUpperCase()}_API_KEY`] || '']).filter(([, k]) => k));
const settings = { apiKeys: envKeys };

let cache = {};
try { if (!fresh) cache = JSON.parse(fs.readFileSync(cacheFile)); } catch {}
const saveCache = () => { fs.mkdirSync(new URL('../.tmp/', here), { recursive: true }); fs.writeFileSync(cacheFile, JSON.stringify(cache, null, 1)); };

function judgeProvider() {
  const id = argAfter('--judge-provider') || process.env.JUDGE_PROVIDER || 'nvidia';
  if (!PROVIDERS[id]) throw new Error(`알 수 없는 채점 제공자: ${id}`);
  const p = providerFor(id, process.env.JUDGE_MODEL || null, admin, settings);
  if (!p.apiKey && !p.def.keyOptional) throw new Error(`채점에 쓸 ${id.toUpperCase()}_API_KEY가 없어요.`);
  return p;
}

async function reachable(baseUrl) {
  try { const r = await fetch(baseUrl.replace(/\/v1$/, '') + '/api/version', { signal: AbortSignal.timeout(1500) }); return r.ok; } catch { return false; }
}

// 확장 background agentDeps와 같이: fallbackChain(키 있는 것) → agent.providerOrder로 자리만 바꿈. 채점 계열은 뺀다
async function generationChain() {
  const judge = doJudge ? judgeProvider() : null;
  const finish = chain => {
    const out = judge ? withoutFamily(chain, judge) : chain;
    if (!out.length) throw new Error(`채점 계열(${familyOf(judge)})을 빼고 나니 생성에 쓸 모델이 없어요.`);
    return out;
  };
  if (forced) {
    if (!PROVIDERS[forced]) throw new Error(`알 수 없는 제공자: ${forced}`);
    const p = providerFor(forced, process.env[`${forced.toUpperCase()}_MODEL`] || null, admin, settings);
    if (!p.apiKey && !p.def.keyOptional) throw new Error(`${forced.toUpperCase()}_API_KEY가 없어요.`);
    return finish([p]);
  }
  const usable = [];
  for (const { provider, model } of admin.fallbackChain || []) {
    if (!PROVIDERS[provider]) continue;
    const p = providerFor(provider, model, admin, settings);
    if (p.def.local ? await reachable(p.baseUrl) : !!p.apiKey) usable.push(p);
  }
  if (!usable.length) throw new Error('생성에 쓸 제공자가 없어요. GEMINI_API_KEY 같은 키를 환경변수로 넣어 주세요.');
  const unreachable = new Set((admin.fallbackChain || []).filter(e => PROVIDERS[e.provider]?.local && !usable.some(u => u.id === e.provider)).map(e => e.provider));
  const chain = buildChain(usable[0], admin, settings).filter(p => !unreachable.has(p.id) && (p.def.local || p.apiKey));
  return finish(reorderChain(chain, admin.agent?.providerOrder));
}

let lastCall = 0, waited = 0;
const modelClock = () => Date.now() - waited;
async function paced(fn) {
  const gap = 60_000 / rpm, wait = lastCall + gap - Date.now();
  if (wait > 0) { await new Promise(r => setTimeout(r, wait)); waited += wait; }
  lastCall = Date.now();
  return fn();
}
const transient = e => e.status === 429 || e.status >= 500 || /시간이 초과/.test(e.message);
async function withLimitRetry(fn) {
  for (let tries = 0; ; tries++) {
    try { return await paced(fn); } catch (e) {
      if (tries >= 3 || !transient(e)) throw e;
      console.log(`  ${e.status || e.message}, 30초 뒤 다시 (${tries + 1}/3)`);
      await new Promise(r => setTimeout(r, 30_000));
      waited += 30_000;
    }
  }
}
const cooldownState = {};
const cooldowns = { get: async () => ({ ...cooldownState }), set: async obj => { Object.assign(cooldownState, obj); } };

let rows = [];
let meta = {};
const save = () => {
  fs.mkdirSync(new URL('../.tmp/', here), { recursive: true });
  fs.writeFileSync(outFile, JSON.stringify({ date: today, ...meta, rows }, null, 2));
};

async function openEmbedder() {
  if (useFallback) return { id: 'fallback-ngram', embed: async texts => texts.map(t => hashEmbed(t)), close: async () => {} };
  const { openBrowserEmbedder } = await import('./browser-embedder.mjs');
  console.log(`확장 안에서 임베딩 모델 준비 중: ${admin.embedding.model} (${admin.embedding.dtype})`);
  const be = await openBrowserEmbedder();
  return { id: `${admin.embedding.model} ${admin.embedding.dtype}`, embed: (texts, kind) => be.embed(texts, kind), close: () => be.close() };
}

async function run(cases) {
  const chain = impactOnly ? [] : await generationChain();
  const gen = chain.map(modelKey).join('>');
  if (!impactOnly) console.log(`진단 체인(agent.providerOrder): ${chain.map(modelKey).join(' → ')}`);
  const emb = await openEmbedder();
  meta = { ...meta, embedder: emb.id, chain: chain.map(modelKey), impactOnly };
  let calls = 0;
  try {
    const its = embedItems(graph, admin.retrieval);
    const vs = await emb.embed(its.map(it => it.text), 'passage');
    const vecs = new Map(its.map((it, i) => [it.key, vs[i]]));
    const qcache = new Map();
    const embedQuery = async t => { if (!qcache.has(t)) qcache.set(t, (await emb.embed([t], 'query'))[0]); return qcache.get(t); };
    const embedPassages = texts => emb.embed(texts, 'passage');
    const searchGraph = makeSearchGraph({ graph, vecs, embedQuery, retrieval: admin.retrieval });
    // 과거 피드백 기록 흉내: 가드 문장(잘 맞던 문장) + 측정셋의 다른 문장
    const histSentences = [...new Set([...guardSentences, ...items.map(it => it.sentence)])];
    // T-234: 지금 1위가 평가셋 정답인 문장(잘 맞던 문장)은 그 개념 👍 기록으로(👍 벡터 저장 판정, 맞던 문장 잃음을 센다)
    const expectBy = new Map(evalSet.map(c => [c.sentence, c.expectNodes || []]));
    const historyAll = syntheticHistory(await Promise.all(histSentences.map(async s => {
      const vec = await embedQuery(s);
      const top = retrieve(vec, graph, vecs, { ...retrievalFor(admin.retrieval, graph), aliasText: s })[0]?.id;
      return { sentence: s, vec, upNodeId: top && expectBy.get(s)?.includes(top) ? top : null };
    })));
    meta.historyUp = historyAll.filter(h => h.vote === 'up').length;
    meta.history = historyAll.length;
    const used = new Set();
    const ask = async (system, user, opts) => {
      if (calls >= maxCalls) throw Object.assign(new Error('--max-calls 상한'), { budget: true });
      calls++;
      const r = await withLimitRetry(() => completeWithFallback(chain, system, user, opts, { cooldowns, cooldown: admin.cooldown }));
      used.add(modelKey(r.provider));
      return r.text;
    };

    for (const [i, item] of cases.entries()) {
      const q = await embedQuery(item.sentence);
      const orig = buildOrig(item, { q, graph, vecs, retrieval: admin.retrieval });
      let row;
      if (impactOnly) {
        // LLM 없이: expectNodes 첫 개념을 새 비유의 개념으로 친다(회귀 확인만 재는 기준선)
        const nodeId = item.expectNodes?.[0];
        row = { id: item.id, sentence: item.sentence, expect: item.expect, downNodeId: item.orig.nodeId, candidateIds: orig.candidates.map(c => c.id), origRank: orig.origRank,
          analogy: nodeId ? '(가정)' : '', evidence: nodeId ? { nodeId } : null, calls: 0, steps: 0, ms: 0 };
      } else {
        const ck = caseKey(gen, emb.id, item);
        row = cache[ck];
        if (!row) {
          if (calls + DIAGNOSE_MAX_CALLS > maxCalls) { console.log(`  --max-calls ${maxCalls}에 닿아 멈춰요`); break; }
          used.clear();
          row = await runDiagnoseCase({ item, graph, orig, ask, searchGraph, blocklist, now: modelClock });
          row.provider = [...used].join(',');
          if (!row.error && row.stop !== 'llm-error') { cache[ck] = row; saveCache(); }
        } else row = { ...row, cached: true };
        row.score = scoreDiagnoseRow(row, item, graph);
      }
      // 회귀 확인(LLM 없음): 이 문항 문장은 과거 기록에서 뺀다
      const history = historyAll.filter(h => h.sentence !== item.sentence);
      row.impact = await measureImpact({ row, graph, vecs, history, q, retrieval: admin.retrieval, embedPassages });
      if (impactOnly) row.score = { shown: !!row.analogy };
      rows.push(row);
      save();
      const im = row.impact ? ` | 전 ${row.impact.beforeRank ?? '—'}위 → 고정 ${row.impact.pin.targetRank ?? '밖'}위·변화 ${row.impact.pin.changed.length} · 예문 ${row.impact.example?.targetRank ?? '밖'}위·변화 ${row.impact.example?.changed.length ?? '—'}` : '';
      if (impactOnly) { console.log(`  ${i + 1}/${cases.length} ${item.id} [${row.evidence?.nodeId || '없음'}]${im}`); continue; }
      const s = row.score;
      const tag = row.error ? `✗ ${row.error.slice(0, 60)}` : row.analogy ? `[${row.evidence?.nodeId}]` : row.stop ? `(멈춤 ${row.stop})` : '(비유 없음)';
      console.log(`  ${i + 1}/${cases.length} ${item.id} 원인 ${s.cause || '—'}${s.causeOk == null ? '' : s.causeOk ? ' ○' : ' ✗'} ${tag} 기대 ${s.expectOk ? '○' : '✗'}${s.violation ? ` 위반 ${s.violation}` : ''} 호출 ${row.calls} ${row.ms}ms${row.cached ? ' (캐시)' : ''}${im}`);
      if (row.analogy) console.log(`      → ${row.analogy}`);
    }
  } finally {
    await emb.close();
  }
  meta.genCalls = calls;
  console.log(`이번 실행 생성 LLM 호출 ${calls}회`);
}

async function judgeRows() {
  const judge = judgeProvider();
  const jk = modelKey(judge);
  meta.judgeModel = jk;
  const byId = new Map(items.map(it => [it.id, it]));
  console.log(`\n채점 모델: ${jk}`);
  for (const [i, r] of rows.entries()) {
    if (r.error || !r.analogy) continue;
    if ((r.provider || '').split(',').some(m => m && m.split('/')[0] === familyOf(judge))) { r.judge = null; r.judgeError = '채점 계열과 같은 제공자가 생성함'; continue; }
    const key = judgeKey(jk, r);
    if (cache[key]) { r.judge = cache[key]; r.judgeModel = jk; continue; }
    const p = buildDiagnoseJudgePrompt(r, graph, byId.get(r.id));
    try {
      const text = await withLimitRetry(() => complete(judge, p.system, p.user, { json: true }));
      r.judge = parseDiagnoseJudge(text);
      if (!r.judge) r.judgeError = '채점 응답을 해석하지 못했어요: ' + text.slice(0, 120);
      else { cache[key] = r.judge; saveCache(); }
    } catch (e) {
      r.judge = null;
      r.judgeError = e.message.slice(0, 200);
    }
    r.judgeModel = jk;
    save();
    console.log(`  ${i + 1}/${rows.length} ${r.id} ${r.judge ? `받아들일 만함 ${r.judge.acceptable ? '○' : '✗'} ${r.judge.better} 근거 ${r.judge.grounded ? '○' : '✗'}` : `✗ ${r.judgeError.slice(0, 60)}`}`);
  }
}

const stop = e => {
  if (rows.length) { try { save(); console.error(`\n지금까지 결과 ${rows.length}건 저장: ${outFile.pathname}`); } catch {} }
  console.error(`\n멈췄어요: ${e?.message ?? e}`);
  process.exit(1);
};
process.on('uncaughtException', stop);
process.on('unhandledRejection', stop);

if (fromFile) {
  const saved = JSON.parse(fs.readFileSync(fromFile));
  rows = saved.rows;
  meta = { embedder: saved.embedder, chain: saved.chain, genCalls: saved.genCalls, history: saved.history };
  const byId = new Map(items.map(it => [it.id, it]));
  for (const r of rows) r.score = scoreDiagnoseRow(r, byId.get(r.id) || {}, graph);
  console.log(`저장된 결과 ${rows.length}건: ${fromFile}`);
} else {
  const limit = parseLimit(has('--limit') ? argAfter('--limit') ?? '' : null);
  // --only dg09,dg10: 그 문항만(한도로 끊긴 문항을 다시 돌릴 때, T-234)
  const only = argAfter('--only') ? new Set(argAfter('--only').split(',').map(x => x.trim())) : null;
  const cases = (only ? items.filter(it => only.has(it.id)) : items).slice(0, limit);
  console.log(`교정 진단 ${cases.length}문항 · 분당 ${rpm}회${Number.isFinite(maxCalls) ? ` · 생성 호출 상한 ${maxCalls}` : ''}${impactOnly ? ' · 회귀 확인만(LLM 없음)' : ''}`);
  await run(cases);
}
if (rows.length) save();
if (doJudge && !impactOnly) { await judgeRows(); if (rows.length) save(); }

const s = summarizeDiagnose(rows);
console.log(rows.length ? `\n결과 저장: ${outFile.pathname}` : '\n결과 없음(저장 안 함)');
const embLabel = `${meta.embedder || '—'}${useFallback ? ' · 대체 임베더(Node)' : ' · 실제 확장'}`;
console.log(`임베더: ${embLabel} · 과거 기록 흉내 ${meta.history ?? '—'}문장(👍 ${meta.historyUp ?? '—'})`);
for (const l of diagnoseSummaryLines(s)) console.log(l);
for (const v of s.violations) console.log(`  ✗ 위반 ${v.id} ${v.kind}: ${v.analogy.slice(0, 60)}`);
for (const v of s.judgeViolations) console.log(`  ✗ 채점 근거 위반 ${v.id}: ${v.analogy.slice(0, 50)} — ${v.reason}`);
const gens = [...new Set(rows.flatMap(r => (r.provider || '').split(',')).filter(Boolean))];
console.log(`\nEVAL_LOG 한 줄:\n${diagnoseLogRow(s, { date: today, gen: gens, judge: meta.judgeModel || '—', embedder: embLabel })}`);
