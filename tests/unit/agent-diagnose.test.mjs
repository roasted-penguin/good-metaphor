// 👎 교정 진단 에이전트(T-220, ADR 0017 에이전트 3): 원인 진단, 검증기(규칙 1·근거·금칙어·끝맺음), 상한, 쓰기 제안
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  DIAGNOSE_CAUSES, DIAGNOSE_UNKNOWN_TEXT, DIAGNOSE_BUTTON_TEXT, DIAGNOSE_CAP_TEXT, DIAGNOSE_MAX_STEPS, DIAGNOSE_MAX_CALLS, DIAGNOSE_MAX_VERIFIES,
  parseDiagnosis, diagnoseHints, buildDiagnosePrompt, verifyDiagnosis, runDiagnose, diagnoseAction,
  diagnoseProblems, chipCheck, actionDefaults, DIAGNOSE_PROMPT_VERSION, DIAGNOSE_MAX_CORRECTIONS
} from '../../extension/lib/agent-diagnose.js';
import { AGENT_STOP_TEXT } from '../../extension/lib/agent.js';
import { FOLLOWUP_TOOL_NAMES } from '../../extension/lib/agent-tools.js';
import { REJECTED_TEXT } from '../../extension/lib/analogy-server.js';
import { GROUNDING_REJECTED_TEXT } from '../../extension/lib/grounding.js';
import { BLOCKED_REJECTED_TEXT } from '../../extension/lib/blocklist.js';
import { mergeGraphs } from '../../extension/lib/graph.js';
import { loadInterestGraph } from '../../tools/load-graph.mjs';

const COMMON = loadInterestGraph('maplestory');
const GRAPH = mergeGraphs(COMMON, null);
const node = id => GRAPH.nodes.find(n => n.id === id);
const SF = node('starforce');
const CUBE = node('cube');
const BLOCK = [{ term: '나쁜말', variants: [], status: '승인' }]; // 금칙어는 테스트 코드 안에만(규칙 11)
const PAYLOAD = { sentence: '확률형 강화는 실패하면 들인 비용만 날아간다.', word: '강화', context: '앞 문장이에요.', pageTitle: '제목' };
const ORIG = {
  meaning: '실패하면 손해라는 뜻이에요.',
  analogy: '메이플로 치면 메소와 같아요.',
  evidence: { nodeId: 'meso', nodeLabel: '메소' },
  candidates: [
    { id: 'meso', label: '메소', score: 0.81, tagId: 'currency', tag: '화폐', tagSim: 0.4 },
    { id: 'starforce', label: SF.label, score: 0.805, tagId: 'prob_upgrade', tag: '확률 강화', tagSim: 0.7 },
    { id: 'cube', label: CUBE.label, score: 0.7 }
  ],
  grounding: { ok: true },
  ending: { ok: true }
};
const okFinal = (over = {}) => ({ diagnosis: { cause: 'structure' }, answer: '메이플로 치면 스타포스 강화와 같은 구조예요.', nodeId: 'starforce', usedFact: SF.facts[0], ...over });

function scripted(answers) {
  const calls = [];
  const ask = async (system, user, opts) => {
    calls.push({ system, user, opts });
    const a = answers[Math.min(calls.length - 1, answers.length - 1)];
    if (a instanceof Error) throw a;
    return typeof a === 'string' ? a : JSON.stringify(a);
  };
  return { ask, calls };
}

test('parseDiagnosis: 알려진 원인은 고정 문구, 모르는 값·없음은 unknown', () => {
  for (const [k, label] of Object.entries(DIAGNOSE_CAUSES)) assert.deepEqual(parseDiagnosis({ diagnosis: { cause: k } }), { cause: k, label });
  assert.deepEqual(parseDiagnosis({ diagnosis: { cause: '지어낸 원인' } }), { cause: 'unknown', label: DIAGNOSE_UNKNOWN_TEXT });
  assert.deepEqual(parseDiagnosis({}), { cause: 'unknown', label: DIAGNOSE_UNKNOWN_TEXT });
  assert.deepEqual(parseDiagnosis({ diagnosis: 'tone' }), { cause: 'tone', label: DIAGNOSE_CAUSES.tone }, '문자열도 받는다');
  assert.ok(Object.keys(DIAGNOSE_CAUSES).includes('none'));
  for (const label of Object.values(DIAGNOSE_CAUSES)) assert.match(label, /요\.$/, '해요체');
});

test('diagnoseHints: 원래 결과 기록에서 코드가 본 단서(근거·끝맺음·태그·점수 차). 이유 칩은 단서가 아니다(T-234)', () => {
  assert.ok(diagnoseHints({ ...ORIG, grounding: { ok: false, reason: 'number-outside' } }).some(h => h.cause === 'number'));
  assert.ok(diagnoseHints({ ...ORIG, grounding: { ok: false, reason: 'fact-mismatch' } }).some(h => h.cause === 'facts'));
  assert.ok(diagnoseHints({ ...ORIG, ending: { ok: false } }).some(h => h.cause === 'tone'));
  const plain = diagnoseHints(ORIG);
  assert.ok(plain.some(h => h.cause === 'tag'), '근거 개념 태그 유사도가 낮다');
  assert.ok(plain.some(h => /차이/.test(h.text)), '1·2위 점수 차가 작다');
  // T-221: 칩 단서가 거의 그대로 원인이 됐다 → 칩은 프롬프트에 "확인할 것"으로 따로
  for (const reason of ['forced', 'meaning', 'fact', 'none']) assert.deepEqual(diagnoseHints({ reason }), [], reason);
  assert.deepEqual(diagnoseHints({}), []);
});

test('buildDiagnosePrompt: 원인 목록·도구·원래 비유·뺀 개념, 보내는 글은 호버 범위', () => {
  const { system, user } = buildDiagnosePrompt({ domain: '메이플스토리', analogyPrefix: '메이플로 치면', payload: PAYLOAD, orig: ORIG, rerun: { analogy: '다시 만든 비유예요.', evidence: { nodeId: 'starforce', nodeLabel: SF.label } }, excluded: ['meso'], candidates: [{ id: 'starforce', label: SF.label }], hints: diagnoseHints(ORIG) });
  assert.match(system, /왜 틀렸는지 진단/);
  for (const k of Object.keys(DIAGNOSE_CAUSES)) assert.match(system, new RegExp(`"?${k}"?`));
  for (const name of FOLLOWUP_TOOL_NAMES) assert.match(system, new RegExp(name));
  assert.match(system, /해요체/);
  assert.match(system, /멸칭/);
  assert.match(user, /설명할 문장: 확률형 강화는/);
  assert.match(user, /앞 문장: 앞 문장이에요\./);
  assert.match(user, /👎한 비유: 메이플로 치면 메소와 같아요\./);
  assert.match(user, /쓰지 말 개념: id=meso/);
  assert.match(user, /다시 만든 비유: 다시 만든 비유예요\./);
  assert.match(user, /id=starforce/);
  assert.match(user, /\[코드가 본 단서\]/);
  assert.ok(!user.includes('문단'), '문단은 보내지 않는다');
});

test('buildDiagnosePrompt(T-234): 답 전에 facts 읽기·usedFact 글자 그대로·없음 기준·칩은 확인할 것·첫 행동 예시', () => {
  const { system, user } = buildDiagnosePrompt({ domain: '메이플스토리', analogyPrefix: '메이플로 치면', payload: PAYLOAD, orig: { ...ORIG, reason: 'forced' }, excluded: [{ id: 'meso', label: '메소' }], candidates: [{ id: 'starforce', label: SF.label }], hints: diagnoseHints(ORIG) });
  assert.match(system, /먼저 그 개념의 facts를 도구로 읽는다/);
  assert.match(system, /글자 그대로 복사/);
  assert.match(system, /함수 호출 기능은 쓰지 않는다/);
  assert.match(system, /"맞는 개념 없음" 기준/);
  assert.match(system, /펭귄은 날지 못한다/, '관심사와 상관없는 없음 예시');
  assert.match(system, /틀릴 수 있다/, '이유 칩은 증거로 확인');
  assert.match(system, /get_node_facts로 다시 읽지 않는다/);
  assert.match(user, /\[사용자가 고른 이유\] 비유가 억지예요 \(증거로 확인할 것/);
  assert.ok(!user.split('\n').some(l => l.startsWith('- ') && l.includes('사용자')), '칩은 단서 목록에 없다');
  assert.match(user, /\[순서\]/);
  assert.match(user, /"action": "search_graph", "args": \{"text": "<문장의 핵심 구조>", "exclude": \["meso"\]\}/, '첫 행동 예시는 👎한 개념을 뺀 검색');
  const none = buildDiagnosePrompt({ domain: '메이플스토리', payload: PAYLOAD, orig: ORIG });
  assert.match(none.user, /\[사용자가 고른 이유\] \(고르지 않음\)/);
  assert.match(DIAGNOSE_PROMPT_VERSION, /^T-23[457]/);
});

const V = (final, over = {}) => verifyDiagnosis({ final, graph: GRAPH, allowed: new Set(['starforce', 'cube', 'meso']), excluded: new Set(['meso']), sentence: PAYLOAD.sentence, context: PAYLOAD.context, blocklist: BLOCK, ...over });

test('verifyDiagnosis: 통과하면 진단·새 비유·근거', () => {
  const v = V(okFinal());
  assert.equal(v.ok, true);
  assert.equal(v.value.analogy, okFinal().answer);
  assert.equal(v.value.evidence.nodeId, 'starforce');
  assert.deepEqual(v.value.diagnosis, { cause: 'structure', label: DIAGNOSE_CAUSES.structure });
});

test('verifyDiagnosis: 👎한 개념·후보 밖(규칙 1)·근거 밖 사실·지어낸 숫자·금칙어·~습니다는 진다', () => {
  const ex = V(okFinal({ nodeId: 'meso', usedFact: node('meso').facts[0], answer: '메이플로 치면 메소와 같아요.' }));
  assert.equal(ex.ok, false); assert.equal(ex.reason, 'excluded'); assert.match(ex.feedback, /👎/);
  const out = V(okFinal({ nodeId: 'level_exp', usedFact: node('level_exp').facts[0] }));
  assert.equal(out.ok, false); assert.equal(out.reason, 'rule1'); assert.equal(out.rejected, REJECTED_TEXT);
  const ghost = V(okFinal({ nodeId: 'ghost' }));
  assert.equal(ghost.reason, 'rule1');
  const fact = V(okFinal({ usedFact: '스타포스는 하루 세 번만 할 수 있다.' }));
  assert.equal(fact.reason, 'grounding'); assert.equal(fact.rejected, GROUNDING_REJECTED_TEXT);
  const num = V(okFinal({ answer: '메이플로 치면 스타포스를 777번 누르는 것과 같아요.' }));
  assert.equal(num.reason, 'grounding');
  const bad = V(okFinal({ answer: '메이플로 치면 나쁜말 같은 스타포스 강화예요.' }));
  assert.equal(bad.reason, 'blocked'); assert.equal(bad.rejected, BLOCKED_REJECTED_TEXT);
  const formal = V(okFinal({ answer: '메이플로 치면 스타포스 강화와 같은 구조입니다.' }));
  assert.equal(formal.reason, 'ending'); assert.match(formal.feedback, /해요체/);
  const empty = V(okFinal({ answer: '', nodeId: 'starforce' }));
  assert.equal(empty.ok, false);
  const noNode = V(okFinal({ nodeId: null, usedFact: '' }));
  assert.equal(noNode.reason, 'no-node', '원인이 none이 아니면 새 개념이 있어야 한다');
});

test('verifyDiagnosis(T-234): 근거 실패면 그 개념 facts를 실어 되묻고 read에 남긴다', () => {
  const fact = V(okFinal({ usedFact: '스타포스는 하루 세 번만 할 수 있다.' }));
  assert.equal(fact.reason, 'grounding');
  assert.ok(fact.feedback.includes(JSON.stringify(SF.facts)), 'facts 배열을 그대로 싣는다');
  assert.match(fact.feedback, /cause "none"/);
  assert.deepEqual(fact.read, ['starforce']);
  assert.equal(V(okFinal({ nodeId: 'level_exp', usedFact: node('level_exp').facts[0] })).read, undefined, '후보 밖(규칙 1)은 facts를 싣지 않는다');
});

test('diagnoseProblems(T-234): facts 안 읽음·usedFact 빔·영어 낱말은 고칠 기회, 문제없으면 null', () => {
  const read = new Set(['starforce']);
  assert.equal(diagnoseProblems({ final: okFinal(), graph: GRAPH, factsRead: read, sentence: PAYLOAD.sentence }), null);
  const unread = diagnoseProblems({ final: okFinal(), graph: GRAPH, factsRead: new Set(), sentence: PAYLOAD.sentence });
  assert.deepEqual(unread.reasons, ['unread']);
  assert.deepEqual(unread.read, ['starforce']);
  assert.ok(unread.feedback.includes(JSON.stringify(SF.facts)));
  assert.deepEqual(diagnoseProblems({ final: okFinal({ usedFact: '' }), graph: GRAPH, factsRead: read }).reasons, ['no-fact']);
  assert.deepEqual(diagnoseProblems({ final: okFinal({ answer: '메이플로 치면 스타포스처럼 harder해져요.' }), graph: GRAPH, factsRead: read, sentence: PAYLOAD.sentence }).reasons, ['english']);
  assert.equal(diagnoseProblems({ final: { diagnosis: { cause: 'none' }, answer: '', nodeId: null, usedFact: '' }, graph: GRAPH }), null, '없음 답은 되묻지 않는다');
  assert.equal(diagnoseProblems({ final: { diagnosis: { cause: 'none' }, answer: '이 문장에는 맞는 개념이 없어요.', nodeId: null, usedFact: '' }, graph: GRAPH }), null, '없음 설명도 되묻지 않는다');
  assert.deepEqual(diagnoseProblems({ final: { diagnosis: { cause: 'none' }, answer: '메이플로 치면 메소를 많이 풀면 가치가 떨어지는 것과 같아요.', nodeId: null, usedFact: '' }, graph: GRAPH }).reasons, ['analogy-without-node'], '없다면서 비유(T-234 로컬 확인 dg03)');
  assert.deepEqual(diagnoseProblems({ final: okFinal({ diagnosis: { cause: 'none' } }), graph: GRAPH, factsRead: read }).reasons, ['none-with-node'], '없음이라면서 새 비유');
});

test('diagnoseHints(T-235): 끝맺음만 틀리고 근거 검사는 지났으면 같은 구조의 다른 개념으로 가라는 단서, 근거도 틀렸으면 그 말은 없다', () => {
  const toneOnly = diagnoseHints({ ...ORIG, ending: { ok: false } }).find(h => h.cause === 'tone');
  assert.match(toneOnly.text, /같은 구조/);
  assert.match(toneOnly.text, /none이 아니다/);
  const both = diagnoseHints({ ...ORIG, ending: { ok: false }, grounding: { ok: false, reason: 'fact-mismatch' } }).find(h => h.cause === 'tone');
  assert.doesNotMatch(both.text, /같은 구조/);
});

test('diagnoseProblems(T-235): 말투만 틀린 결과에 facts를 읽고도 none이면 한 번 되묻는다(읽은 개념 id를 싣는다)', () => {
  const none = { diagnosis: { cause: 'none' }, answer: '', nodeId: null, usedFact: '' };
  const read = new Set(['level_exp', 'hyper_stat']);
  const p = diagnoseProblems({ final: none, graph: GRAPH, factsRead: read, toneOnly: true });
  assert.deepEqual(p.reasons, ['none-after-tone']);
  assert.match(p.feedback, /level_exp/);
  assert.match(p.feedback, /hyper_stat/);
  assert.match(p.feedback, /"tone"/);
  assert.deepEqual(p.read, []);
  assert.equal(diagnoseProblems({ final: none, graph: GRAPH, factsRead: read }), null, '말투 단서가 없으면 none은 그대로');
  assert.equal(diagnoseProblems({ final: none, graph: GRAPH, factsRead: new Set(), toneOnly: true }), null, 'facts를 하나도 안 읽었으면 그대로(같은 구조 개념을 못 봄)');
  assert.equal(diagnoseProblems({ final: { ...none, diagnosis: { cause: 'tone' } }, graph: GRAPH, factsRead: read, toneOnly: true }), null, 'none이 아니면 이 되묻기는 없다(검증기가 no-node로 처리)');
});

test('chipCheck(T-234): 이유 칩과 원인이 같은 뜻인지, 모델이 적은 chip', () => {
  assert.deepEqual(chipCheck({ diagnosis: { cause: 'tag', chip: 'agree' } }, 'forced'), { reason: 'forced', said: 'agree', agrees: true });
  assert.deepEqual(chipCheck({ diagnosis: { cause: 'none', chip: 'disagree' } }, 'forced'), { reason: 'forced', said: 'disagree', agrees: false });
  assert.deepEqual(chipCheck({ diagnosis: { cause: 'tone' } }, null), { reason: null, said: null, agrees: null });
  assert.equal(chipCheck({ diagnosis: { cause: 'number' } }, 'fact').agrees, true);
});

test('verifyDiagnosis: 원인 none + nodeId null이면 비유 없이 통과(억지 비유 금지)', () => {
  const v = V({ diagnosis: { cause: 'none' }, answer: '', nodeId: null, usedFact: '' });
  assert.equal(v.ok, true);
  assert.equal(v.value.analogy, '');
  assert.equal(v.value.evidence, null);
  assert.equal(v.value.diagnosis.cause, 'none');
});

test('runDiagnose: 도구 → final 통과 → 한 줄 진단 + 새 비유, 상한·trace', async () => {
  const { ask, calls } = scripted([
    { action: 'get_node_facts', args: { nodeId: 'starforce' } },
    { final: okFinal() }
  ]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask, searchGraph: async () => [], blocklist: BLOCK });
  assert.equal(r.analogy, okFinal().answer);
  assert.equal(r.evidence.nodeId, 'starforce');
  assert.equal(r.diagnosis.label, DIAGNOSE_CAUSES.structure);
  assert.equal(r.stopText, null);
  assert.deepEqual(r.debug.trace.map(t => t.type), ['action', 'final', 'verify']);
  assert.equal(r.debug.calls, 2);
  assert.match(calls[0].system, /왜 틀렸는지 진단/);
  assert.ok(DIAGNOSE_MAX_STEPS >= 3 && DIAGNOSE_MAX_CALLS >= 3 && DIAGNOSE_MAX_VERIFIES === 2);
});

test('runDiagnose: 후보 밖 개념을 두 번 대면 비유를 숨기고 "여기까지 했어요"(규칙 1), 실패 이유가 다음 요청에', async () => {
  const bad = okFinal({ nodeId: 'level_exp', usedFact: node('level_exp').facts[0], answer: '메이플로 치면 레벨업과 같아요.' });
  const { ask, calls } = scripted([{ final: bad }]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask, searchGraph: async () => [], blocklist: BLOCK });
  assert.equal(r.analogy, '');
  assert.equal(r.evidence, null);
  assert.ok(r.stopText.startsWith(AGENT_STOP_TEXT));
  assert.equal(r.rejected, REJECTED_TEXT);
  assert.equal(r.debug.stop, 'verify');
  assert.equal(calls.length, DIAGNOSE_MAX_VERIFIES);
  assert.match(calls[1].user, /\[검증 실패\]/);
  assert.equal(r.diagnosis.cause, 'structure', '진단 문구는 고정 문구라 보여 준다');
});

test('runDiagnose: 도구로 본 개념은 후보 밖이어도 쓸 수 있다(이번 실행에서 본 노드)', async () => {
  const lv = node('level_exp');
  const { ask } = scripted([
    { action: 'search_by_tag', args: { tagId: lv.tags[0], exclude: ['meso'] } },
    { final: okFinal({ nodeId: 'level_exp', usedFact: lv.facts[0], answer: `메이플로 치면 ${lv.label}와 같아요.` }) }
  ]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask, searchGraph: async () => [], blocklist: BLOCK });
  assert.equal(r.evidence?.nodeId, 'level_exp');
});

test('runDiagnose(T-234): facts를 읽지 않고 지어낸 usedFact → facts를 실어 되묻고, 고친 답이 보인다(T-221 멈춤 5건의 모양)', async () => {
  const { ask, calls } = scripted([
    { final: okFinal({ usedFact: '스타포스는 강화할수록 비용이 오른다고 한다.' }) },
    { final: okFinal() }
  ]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask, searchGraph: async () => [], blocklist: BLOCK });
  assert.equal(r.evidence?.nodeId, 'starforce');
  assert.equal(calls.length, 2);
  assert.ok(calls[1].user.includes(JSON.stringify(SF.facts)), '되묻기에 facts');
  assert.deepEqual(r.debug.trace.filter(t => t.type === 'verify').map(t => t.reason ?? 'ok'), ['grounding', 'ok']);
  assert.equal(r.debug.corrections, 0, '근거 실패 뒤 facts를 실었으므로 읽은 것으로 친다');
});

test('runDiagnose(T-234): 검증은 지났지만 facts를 안 읽었으면 한 번 되묻고(soft, 시도 수에 안 셈), 고친 답이 지면 되묻기 전 답을 보인다', async () => {
  // 첫 답: usedFact 빈 채 통과(근거 검사는 빈 usedFact를 받는다) → no-fact·unread 되묻기 → 두 번째는 후보 밖 두 번 → 첫 답 유지
  const bad = okFinal({ nodeId: 'level_exp', usedFact: node('level_exp').facts[0], answer: '메이플로 치면 레벨업과 같아요.' });
  const { ask, calls } = scripted([{ final: okFinal({ usedFact: '' }) }, { final: bad }, { final: bad }]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask, searchGraph: async () => [], blocklist: BLOCK });
  assert.equal(calls.length, 3, 'soft 되묻기 1 + 검증 실패 2(시도 상한 그대로)');
  assert.match(calls[1].user, /facts를 읽지 않고 답했어요/);
  assert.equal(r.evidence?.nodeId, 'starforce', '숨김 검사를 지난 첫 답');
  assert.equal(r.debug.keptBeforeCorrection, true);
  assert.equal(r.debug.corrections, DIAGNOSE_MAX_CORRECTIONS);
  // 고친 답이 통과하면 그것
  const s2 = scripted([{ final: okFinal({ usedFact: '' }) }, { final: okFinal() }]);
  const r2 = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask: s2.ask, searchGraph: async () => [], blocklist: BLOCK });
  assert.equal(r2.evidence.nodeId, 'starforce');
  assert.equal(r2.debug.keptBeforeCorrection, undefined);
});

test('runDiagnose(T-234): 없다면서 비유를 쓰면(nodeId null) 한 번 되묻고, 개념으로 고친 답을 보인다', async () => {
  const { ask, calls } = scripted([
    { action: 'get_node_facts', args: { nodeId: 'starforce' } },
    { final: { diagnosis: { cause: 'none' }, answer: '메이플로 치면 스타포스 강화와 같아요.', nodeId: null, usedFact: '' } },
    { final: okFinal() }
  ]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask, searchGraph: async () => [], blocklist: BLOCK });
  assert.equal(calls.length, 3);
  assert.match(calls[2].user, /nodeId가 null이에요/);
  assert.equal(r.evidence?.nodeId, 'starforce');
  assert.equal(r.diagnosis.cause, 'structure');
});

test('runDiagnose(T-235): 말투만 틀린 결과(dg10 모양)에 검색 뒤 none → 한 번 되묻고, 같은 구조 개념으로 고친 답을 보인다', async () => {
  const LV = node('level_exp');
  const orig = { ...ORIG, ending: { ok: false } };
  const searchGraph = async () => [{ id: 'level_exp', label: LV.label, score: 0.8 }];
  const none = { final: { diagnosis: { cause: 'none' }, answer: '', nodeId: null, usedFact: '' } };
  const fixed = { final: { diagnosis: { cause: 'tone' }, answer: '메이플로 치면 레벨이 오를수록 다음 레벨까지 필요한 경험치가 커지는 것과 같아요.', nodeId: 'level_exp', usedFact: LV.facts[0] } };
  const { ask, calls } = scripted([{ action: 'search_graph', args: { text: '단계가 오를수록 커지는 구조', exclude: ['meso'] } }, none, fixed]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig, downNodeIds: ['meso'], ask, searchGraph, blocklist: BLOCK });
  assert.equal(calls.length, 3);
  assert.match(calls[0].user, /같은 구조/, '단서에 같은 구조 안내');
  assert.match(calls[2].user, /level_exp/, '되묻기에 읽은 개념 id');
  assert.equal(r.evidence?.nodeId, 'level_exp');
  assert.equal(r.diagnosis.cause, 'tone');
  assert.equal(r.debug.corrections, 1);
  // 되물어도 none이면 none 그대로(억지로 만들지 않는다)
  const s2 = scripted([{ action: 'search_graph', args: { text: '단계', exclude: ['meso'] } }, none, none]);
  const r2 = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig, downNodeIds: ['meso'], ask: s2.ask, searchGraph, blocklist: BLOCK });
  assert.equal(s2.calls.length, 3);
  assert.equal(r2.diagnosis.cause, 'none');
  assert.equal(r2.analogy, '');
  // 말투 단서가 없으면 none에서 되묻지 않는다(T-234 동작 그대로)
  const s3 = scripted([{ action: 'search_graph', args: { text: '단계', exclude: ['meso'] } }, none]);
  await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask: s3.ask, searchGraph, blocklist: BLOCK });
  assert.equal(s3.calls.length, 2);
});

test('runDiagnose(T-234): 칩과 다른 원인(none)을 골라도 받는다 — debug.chip', async () => {
  const { ask } = scripted([{ final: { diagnosis: { cause: 'none', chip: 'disagree' }, answer: '', nodeId: null, usedFact: '' } }]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: { ...ORIG, reason: 'forced' }, downNodeIds: ['meso'], ask, searchGraph: async () => [] });
  assert.equal(r.diagnosis.cause, 'none');
  assert.equal(r.analogy, '');
  assert.deepEqual(r.debug.chip, { reason: 'forced', said: 'disagree', agrees: false });
});

test('runDiagnose: 하루 상한이면 LLM을 부르지 않고 상한 문구', async () => {
  const { ask, calls } = scripted([{ final: okFinal() }]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask, searchGraph: async () => [], budget: { take: async () => false } });
  assert.equal(calls.length, 0);
  assert.equal(r.capped, true);
  assert.equal(r.stopText, DIAGNOSE_CAP_TEXT);
});

test('runDiagnose: 모델이 끝까지 실패하면(체인 소진) 여기까지 했어요 + 이유', async () => {
  const { ask } = scripted([new Error('429')]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask, searchGraph: async () => [] });
  assert.ok(r.stopText.startsWith(AGENT_STOP_TEXT));
  assert.equal(r.analogy, '');
  assert.equal(r.diagnosis, null);
});

// 쓰기 제안: 피드백 층 고정(누구나) / 내 태그 예문(로그인 + 내 노드 + 내 태그만, corrections.js 거름)
const OV = {
  tags: [{ id: 'u_focus', label: '몰입 시간', examples: ['손으로 적은 예문은 그대로 남아야 한다.'] }],
  nodes: [{ id: 'u:focus', label: '내 몰입 루틴', facts: ['나는 매일 같은 시간에 30분 집중한다.'], tags: ['u_focus', 'daily_accumulation'] }]
};
const UG = mergeGraphs(COMMON, OV);
const COMMON_TAGS = new Set(COMMON.tags.map(t => t.id));
const S = '2026년 목표를 세우고 매일 같은 시간에 공부하면 몰입하는 시간이 길어진다.';

test('diagnoseAction: 로그아웃이면 고정만(예문 쓰기 없음)', () => {
  assert.deepEqual(diagnoseAction({ graph: UG, nodeId: 'u:focus', sentence: S, loggedIn: false, commonTagIds: COMMON_TAGS }), { kind: 'pin', nodeId: 'u:focus', tagId: 'u_focus' });
});

test('diagnoseAction: 로그인 + 내 노드·내 태그면 가린 예문 미리보기', () => {
  const a = diagnoseAction({ graph: UG, nodeId: 'u:focus', sentence: S, loggedIn: true, commonTagIds: COMMON_TAGS });
  assert.equal(a.kind, 'example');
  assert.equal(a.tagId, 'u_focus');
  assert.equal(a.tagLabel, '몰입 시간');
  assert.equal(a.text, '[숫자]년 목표를 세우고 매일 같은 시간에 공부하면 몰입하는 시간이 길어진다.');
});

test('diagnoseAction: 공통 노드·공통 태그·금칙어·너무 짧은 문장·없는 노드는 예문 없음', () => {
  assert.equal(diagnoseAction({ graph: UG, nodeId: 'starforce', sentence: S, loggedIn: true, commonTagIds: COMMON_TAGS }).kind, 'pin');
  assert.equal(diagnoseAction({ graph: UG, nodeId: 'u:focus', tagId: 'daily_accumulation', sentence: S, loggedIn: true, commonTagIds: COMMON_TAGS }).kind, 'pin', '내 노드라도 공통 태그는 운영자 큐로만');
  assert.equal(diagnoseAction({ graph: UG, nodeId: 'u:focus', sentence: `${S} 나쁜말`, loggedIn: true, commonTagIds: COMMON_TAGS, blockTerms: BLOCK }).kind, 'pin');
  assert.equal(diagnoseAction({ graph: UG, nodeId: 'u:focus', sentence: '짧아요', loggedIn: true, commonTagIds: COMMON_TAGS }).kind, 'pin');
  assert.equal(diagnoseAction({ graph: UG, nodeId: 'ghost', sentence: S, loggedIn: true, commonTagIds: COMMON_TAGS }), null);
});

test('actionDefaults(T-234): 예문이 다른 문장을 바꾸거나 확인을 못 했으면 기본은 고정만 + 예문은 한 번 더', () => {
  assert.deepEqual(actionDefaults({ kind: 'pin', impact: { changed: 3 } }), { defaultKind: 'pin', confirmExample: false });
  assert.deepEqual(actionDefaults({ kind: 'example', impact: { changed: 0 } }), { defaultKind: 'example', confirmExample: false });
  assert.deepEqual(actionDefaults({ kind: 'example', impact: { changed: 2 } }), { defaultKind: 'pin', confirmExample: true });
  assert.deepEqual(actionDefaults({ kind: 'example', impact: null }), { defaultKind: 'pin', confirmExample: true });
  assert.deepEqual(actionDefaults(null), { defaultKind: 'pin', confirmExample: false });
});

test('말풍선(content.js): 예문 확인 단계 버튼이 있다(T-234)', () => {
  const src = readFileSync(new URL('../../extension/content.js', import.meta.url), 'utf8');
  for (const act of ['dg-apply-pin', 'dg-ex-ask', 'dg-apply-ex']) assert.ok(src.includes(`data-act="${act}"`), act);
  assert.ok(src.includes('그래도 예문으로 넣기'));
});

test('말풍선 버튼 문구(content.js)가 DIAGNOSE_BUTTON_TEXT와 같다', () => {
  const src = readFileSync(new URL('../../extension/content.js', import.meta.url), 'utf8');
  assert.equal(DIAGNOSE_BUTTON_TEXT, '왜 틀렸는지 살펴볼게요');
  assert.ok(src.includes(`'${DIAGNOSE_BUTTON_TEXT}'`));
});

// ── T-237: 에이전트 답 검증(앞머리 문구·끝맺음 고칠 차례·형식 오류 뒤 개념 없는 답) ──
import { LAST_NOTE } from '../../extension/lib/agent.js';
import { PREFIX_REJECTED_TEXT, ENDING_REJECTED_TEXT } from '../../extension/lib/agent-diagnose.js';

test('verifyDiagnosis(T-237): answer는 관심사 analogyPrefix로 시작해야 한다(dg04 "메로로 치면"은 진다)', () => {
  assert.equal(GRAPH.analogyPrefix, '메이플로 치면');
  const near = V(okFinal({ answer: '메로로 치면 스타포스 강화와 같은 구조예요.' }));
  assert.equal(near.ok, false);
  assert.equal(near.reason, 'prefix');
  assert.ok(near.feedback.includes('"메이플로 치면"'), '정한 문구를 알려 준다');
  assert.equal(near.rejected, PREFIX_REJECTED_TEXT);
  assert.equal(V(okFinal({ answer: '스타포스 강화와 같은 구조예요.' })).reason, 'prefix', '앞머리 없음');
  assert.equal(V(okFinal({ answer: '  메이플로  치면 스타포스 강화와 같은 구조예요.' })).ok, true, '공백 차이는 받는다');
  // 앞머리·끝맺음이 함께 틀리면 한 번에 알려 고칠 차례를 아낀다
  const both = V(okFinal({ answer: '메로로 치면 스타포스 강화와 같은 구조입니다.' }));
  assert.equal(both.reason, 'prefix,ending');
  assert.match(both.feedback, /메이플로 치면/); assert.match(both.feedback, /해요체/);
  // 다른 관심사는 그 관심사의 문구
  const R = mergeGraphs(loadInterestGraph('restaurant'), null);
  const rn = R.nodes[0];
  const rv = f => verifyDiagnosis({ final: { diagnosis: { cause: 'structure' }, nodeId: rn.id, usedFact: rn.facts[0], ...f }, graph: R, allowed: new Set([rn.id]), sentence: PAYLOAD.sentence, context: '' });
  assert.equal(rv({ answer: `${R.analogyPrefix} ${rn.label}와 같은 구조예요.` }).ok, true);
  assert.equal(rv({ answer: `메이플로 치면 ${rn.label}와 같은 구조예요.` }).reason, 'prefix');
});

test('verifyDiagnosis(T-237): 끝맺음 실패 문구는 facts의 ~니다·~다 끝맺음을 따라 쓰지 말라고 알린다', () => {
  const formal = V(okFinal({ answer: '메이플로 치면 강화할수록 비용이 커집니다.' }));
  assert.equal(formal.reason, 'ending');
  assert.equal(formal.rejected, ENDING_REJECTED_TEXT);
  assert.match(formal.feedback, /facts/);
  assert.match(formal.feedback, /usedFact는 글자 그대로/);
});

test('runDiagnose(T-237): 앞머리가 틀린 답은 보이지 않고 되묻는다. 고치면 보이고, 또 틀리면 숨긴다', async () => {
  const near = { final: okFinal({ answer: '메로로 치면 스타포스 강화와 같은 구조예요.' }) };
  const s1 = scripted([{ action: 'get_node_facts', args: { nodeId: 'starforce' } }, near, { final: okFinal() }]);
  const r1 = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask: s1.ask, searchGraph: async () => [], blocklist: BLOCK });
  assert.equal(r1.analogy, okFinal().answer);
  assert.match(s1.calls[2].user, /\[검증 실패\].*메이플로 치면/);
  const s2 = scripted([{ action: 'get_node_facts', args: { nodeId: 'starforce' } }, near, near]);
  const r2 = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask: s2.ask, searchGraph: async () => [], blocklist: BLOCK });
  assert.equal(r2.analogy, '');
  assert.equal(r2.evidence, null);
  assert.equal(r2.rejected, PREFIX_REJECTED_TEXT);
  assert.ok(r2.stopText.startsWith(AGENT_STOP_TEXT));
});

test('runDiagnose(T-237): dg10 모양(검색 두 번 뒤 "~니다") — 셋째 호출에 [마지막 차례], 넷째 호출로 끝맺음을 고쳐 보인다(상한 4 그대로)', async () => {
  const LV = node('level_exp');
  const orig = { ...ORIG, ending: { ok: false } };
  const searchGraph = async () => [{ id: 'level_exp', label: LV.label, score: 0.8 }];
  const formal = { final: { diagnosis: { cause: 'tone' }, answer: '메이플로 치면 레벨이 오를수록 필요한 경험치가 커집니다.', nodeId: 'level_exp', usedFact: LV.facts[0] } };
  const fixed = { final: { ...formal.final, answer: '메이플로 치면 레벨이 오를수록 필요한 경험치가 커지는 것과 같아요.' } };
  const { ask, calls } = scripted([
    { action: 'search_graph', args: { text: '구간이 오를수록 커지는 구조', exclude: ['meso'] } },
    { action: 'search_graph', args: { text: '단계별로 비율이 커짐', exclude: ['meso'] } },
    formal, fixed
  ]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig, downNodeIds: ['meso'], ask, searchGraph, blocklist: BLOCK });
  assert.equal(calls.length, DIAGNOSE_MAX_CALLS);
  assert.ok(!calls[1].user.includes(LAST_NOTE));
  assert.ok(calls[2].user.endsWith(LAST_NOTE), '고칠 차례 하나를 남기고 final을 청한다');
  assert.match(calls[3].user, /\[검증 실패\].*해요체/);
  assert.equal(r.evidence?.nodeId, 'level_exp');
  assert.equal(r.analogy, fixed.final.answer);
  assert.equal(r.debug.stop, null);
});

test('runDiagnose(T-237): 같은 검색 반복·이미 읽은 facts 다시 읽기는 단계를 쓰지 않고 안내만 붙는다', async () => {
  const LV = node('level_exp');
  const searchGraph = async () => [{ id: 'level_exp', label: LV.label, score: 0.8 }];
  const search = { action: 'search_graph', args: { text: '커지는 구조', exclude: ['meso'] } };
  const final = { final: { diagnosis: { cause: 'structure' }, answer: '메이플로 치면 레벨이 오를수록 필요한 경험치가 커지는 것과 같아요.', nodeId: 'level_exp', usedFact: LV.facts[0] } };
  const { ask, calls } = scripted([search, { action: 'get_node_facts', args: { nodeId: 'level_exp' } }, final]);
  const r = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask, searchGraph, blocklist: BLOCK });
  assert.match(calls[2].user, /이미 읽은 facts예요/);
  assert.equal(r.evidence?.nodeId, 'level_exp');
  const s2 = scripted([search, search, final]);
  const r2 = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask: s2.ask, searchGraph, blocklist: BLOCK });
  assert.match(s2.calls[2].user, /\[반복\].*앞 결과: .*level_exp/);
  assert.equal(r2.evidence?.nodeId, 'level_exp');
  assert.equal(r2.debug.steps, 2, '검색 1 + final 1');
});

test('runDiagnose(T-237): dg11 모양 — 검색 뒤 형식 오류, 그다음 nodeId 없는 답이나 후보 밖 답은 보이지 않는다(규칙 1)', async () => {
  const search = { action: 'search_graph', args: { text: '다시 누르려면 기다려야 함', exclude: ['meso'] } };
  const searchGraph = async () => [{ id: 'cube', label: CUBE.label, score: 0.6 }];
  const noNode = { final: { diagnosis: { cause: 'number' }, answer: '메이플로 치면 쿨타임처럼 1분을 기다리는 것과 같아요.', nodeId: null, usedFact: '' } };
  // 형식 오류 → 다시 묻기에 nodeId 없는 답 → 또 nodeId 없는 답: 숨긴다
  const s1 = scripted([search, '함수 호출 모양 글', noNode, noNode]);
  const r1 = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask: s1.ask, searchGraph, blocklist: BLOCK });
  assert.ok(s1.calls[2].user.includes('[형식 오류]'));
  assert.equal(r1.analogy, '');
  assert.equal(r1.evidence, null);
  assert.equal(r1.rejected, REJECTED_TEXT);
  assert.ok(r1.debug.trace.some(t => t.type === 'format'));
  assert.deepEqual(r1.debug.trace.filter(t => t.type === 'verify').map(t => t.reason), ['no-node', 'no-node']);
  // 그래프에는 있지만 후보·도구 결과에 없는 개념(규칙 1)
  const LV = node('level_exp');
  const outside = { final: { diagnosis: { cause: 'structure' }, answer: '메이플로 치면 레벨업과 같아요.', nodeId: 'level_exp', usedFact: LV.facts[0] } };
  const s2 = scripted([search, '글', outside, outside]);
  const r2 = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask: s2.ask, searchGraph, blocklist: BLOCK });
  assert.equal(r2.analogy, '');
  assert.equal(r2.rejected, REJECTED_TEXT);
  // 그래프에 없는 id
  const s3 = scripted([search, '글', { final: { ...outside.final, nodeId: 'ghost' } }]);
  const r3 = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask: s3.ask, searchGraph, blocklist: BLOCK });
  assert.equal(r3.analogy, '');
  assert.equal(r3.evidence, null);
  // 형식 오류 뒤에도 남은 호출로 고치면 보인다(검색으로 본 개념)
  const fixed = { final: { diagnosis: { cause: 'structure' }, answer: `메이플로 치면 ${CUBE.label}와 같은 구조예요.`, nodeId: 'cube', usedFact: CUBE.facts[0] } };
  const s4 = scripted([search, '글', noNode, fixed]);
  const r4 = await runDiagnose({ graph: GRAPH, payload: PAYLOAD, orig: ORIG, downNodeIds: ['meso'], ask: s4.ask, searchGraph, blocklist: BLOCK });
  assert.equal(r4.evidence?.nodeId, 'cube');
  assert.equal(s4.calls.length, DIAGNOSE_MAX_CALLS);
});
