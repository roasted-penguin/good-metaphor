// 에이전트 3 "👎 교정 진단"(T-220, ADR 0017). chrome.* 를 쓰지 않는다.
// 👎 뒤 사용자가 "왜 틀렸는지 살펴볼게요"를 누를 때만 돈다(기본 👎 → 빠른 다시 비유는 그대로, ADR 0010).
// 검증기가 붙은 Reflexion식 루프: LLM은 원인 진단과 새 비유(다른 후보·다른 각도)만 내고, 검증은 코드가 한다.
//   검증기 = 👎한 개념 금지 → 규칙 1(후보 ∪ 이번 실행 도구 결과 노드) → 근거 검사(checkGrounding) → 금칙어(applyBlocklist) → 앞머리 문구(analogyPrefix, T-237)·끝맺음(해요체).
//   지면 실패 이유를 다음 차례 입력으로 넣고(agent.js runAgent verify 훅), 상한에 닿으면 "여기까지 했어요".
// 도구는 이어 묻기(T-216)의 읽기 전용 셋을 그대로 쓴다. 이 모듈은 아무것도 쓰지 않는다.
// 쓰기는 사용자가 말풍선 버튼을 눌러야만 background가 한다: 피드백 층 고정(pick, 규칙 3 예외) 또는
// 로그인 + 내 노드 + 내 태그일 때 내 태그 예문(corrections.js 거름). 공통 그래프·tags.json은 어떤 길로도 쓰지 않는다.
// 보내는 글은 호버와 같은 범위(제목·앞 문장·문장·단어)와 원래 결과 기록뿐이다(문단 전송 보류, ADR 0017 열린 결정 1).
import { runAgent, AGENT_STOP_TEXT } from './agent.js';
import { makeFollowupTools, finalizeAnswer, strayEnglish, analogyWithoutNode, FORMAT_REJECTED_TEXT, STOP_REASON } from './agent-tools.js';
import { REJECTED_TEXT } from './analogy-server.js';
import { endingIssues } from './prompt.js';
import { toExampleCandidates } from './corrections.js';

export const DIAGNOSE_BUTTON_TEXT = '왜 틀렸는지 살펴볼게요';
export const DIAGNOSE_MAX_STEPS = 5;
export const DIAGNOSE_MAX_CALLS = 4;
export const DIAGNOSE_MAX_VERIFIES = 2;
export const DIAGNOSE_CAP_TEXT = '오늘 살펴보기를 다 썼어요. 내일 다시 눌러 주세요.';
export const DIAGNOSE_NONE_TEXT = '더 맞는 개념을 찾지 못했어요. 억지로 만들지 않았어요.';
export const DIAGNOSE_UNKNOWN_TEXT = '원인을 하나로 짚지 못했어요.';
export const EXCLUDED_REJECTED_TEXT = '안 맞는다고 한 개념을 다시 골라서 비유를 숨겼어요.';
export const ENDING_REJECTED_TEXT = '말투가 맞지 않아서 비유를 숨겼어요.';
export const PREFIX_REJECTED_TEXT = '비유 첫머리가 맞지 않아서 비유를 숨겼어요.';
// 검증에 진 final을 고칠 호출을 상한 안에 남겨 둔다(T-237 dg10: 검색 반복으로 상한 4에 닿아 끝맺음을 못 고쳤다). 상한은 늘리지 않는다
export const DIAGNOSE_RESERVE_CALLS = 1;

// 새 비유가 시작해야 할 문구(관심사 analogyPrefix, 없으면 "<관심사>로 치면"). 프롬프트와 검증기가 같이 쓴다(T-237)
export const diagnosePrefix = graph => graph?.analogyPrefix || `${graph?.domain || ''}로 치면`;

// 원인 → 말풍선 한 줄(고정 문구라 LLM 글이 진단 줄에 섞이지 않는다)
export const DIAGNOSE_CAUSES = {
  structure: '후보 개념의 구조가 문장과 달랐어요.',
  tag: '추상 태그가 맞지 않거나 약했어요.',
  facts: '근거 사실이 부족했어요.',
  tone: '말투가 어색했어요.',
  number: '근거에 없는 숫자가 들어갔어요.',
  meaning: '문장 뜻을 잘못 읽었어요.',
  none: '그래프에 맞는 개념이 없었어요.'
};
// 원인 설명(프롬프트용). 원인은 "👎한 비유가 왜 틀렸나"이고, none만 "그래프 어디에도 맞는 개념이 없음"이다(T-234: 둘을 헷갈려
// 더 맞는 개념으로 새 비유를 내면서 none을 고르는 일이 있었다)
const CAUSE_HELP = {
  structure: '👎한 개념의 구조(인과·비용·위험 모양)가 문장과 달랐다. 다른 개념이 더 맞다',
  tag: '👎한 개념에 맞은 추상 태그가 문장 구조와 맞지 않거나 약했다',
  facts: '👎한 개념 facts에 비유를 받칠 사실이 부족했거나 비유가 facts와 달랐다',
  tone: '👎한 비유의 말투가 해요체가 아니거나 어색했다',
  number: '👎한 비유에 근거에 없는 숫자가 들어갔다',
  meaning: '문장 뜻 자체를 잘못 읽었다',
  none: '그래프 어디에도 이 문장에 맞는 개념이 없다(새 비유를 내지 않는다)'
};
// 이유 칩과 같은 뜻의 원인(칩과 진단이 맞는지 debug.chip에 남긴다, T-234)
const REASON_CAUSE = { forced: ['structure', 'tag'], meaning: ['meaning'], fact: ['facts', 'number'], none: ['none'] };
const REASON_TEXT = { forced: '비유가 억지예요', meaning: '뜻이 틀렸어요', fact: '사실이 틀렸어요', none: '맞는 개념이 없어요' };
const TAG_WEAK = 0.5;      // 근거 개념의 태그 유사도가 이보다 낮으면 "태그가 약함" 단서
const MARGIN_SMALL = 0.01; // 1·2위 점수 차가 이보다 작으면 "구조가 애매함" 단서

const isObj = v => v && typeof v === 'object' && !Array.isArray(v);
const squash = v => String(v ?? '').replace(/\s+/g, '');

// 되묻기에 실을 그 개념 facts(글자 그대로 옮기라고 보여 준다)
function factsNote(graph, nodeId) {
  const n = graph.nodes.find(x => x.id === nodeId);
  return `이 개념(id=${nodeId})의 facts: ${JSON.stringify(n?.facts || [])}. usedFact는 이 중 한 문장을 글자 그대로 옮기고, answer는 그 사실로만 쓴다. 이 facts가 문장 구조와 맞지 않으면 cause "none", nodeId null로 답한다.`;
}

// 이유 칩과 진단 원인이 같은 뜻인지(코드가 본 일치 여부). said는 모델이 diagnosis.chip을 적었을 때만(지금 프롬프트는 청하지 않음). 평가·debug용(T-234)
export function chipCheck(final, reason) {
  const said = isObj(final?.diagnosis) && ['agree', 'disagree', 'none'].includes(final.diagnosis.chip) ? final.diagnosis.chip : null;
  const cause = parseDiagnosis(final).cause;
  const agrees = REASON_CAUSE[reason] ? REASON_CAUSE[reason].includes(cause) : null;
  return { reason: reason || null, said, agrees };
}

/**
 * 검증을 지난 final에서 숨기지 않고 고칠 기회만 줄 문제(T-234, 이어 묻기 followupProblems에서 옮김). 없으면 null.
 * - unread: 이번 실행에서 facts를 읽지 않은 개념으로 답함(facts를 실어 되묻는다)
 * - no-fact: 개념을 댔는데 usedFact가 비었음(facts를 실어 되묻는다)
 * - analogy-without-node: nodeId 없이 answer를 씀(원인 none이면 버려지고, 아니면 no-node로 진다)
 * - none-with-node: 원인 none인데 개념으로 새 비유를 냄
 * - english: 한글에 붙은 영어 낱말(원문·그래프에 없는 것)
 * - none-after-tone: 말투만 틀린 결과(toneOnly)인데 facts를 읽고도 none(T-235, 읽은 개념 id를 싣는다)
 * @returns {{ reasons: string[], read: string[], feedback: string } | null}
 */
export function diagnoseProblems({ final, graph, factsRead = new Set(), sentence = '', context = '', toneOnly = false }) {
  const nodeId = typeof final?.nodeId === 'string' && final.nodeId ? final.nodeId : null;
  const answer = typeof final?.answer === 'string' ? final.answer.trim() : '';
  // T-235: 말투만 틀린 결과(근거 검사는 지남)인데 facts를 읽고도 none — 같은 구조 개념을 보고 놓쳤을 수 있어 한 번만 되묻는다(억지로 만들게 하지는 않는다)
  if (toneOnly && !nodeId && parseDiagnosis(final).cause === 'none' && factsRead.size) {
    const ids = [...factsRead].filter(id => graph.nodes.some(n => n.id === id));
    if (ids.length) {
      return { reasons: ['none-after-tone'], read: [], feedback: `원래 비유는 말투(해요체)만 틀렸고 근거 검사는 지났어요. 이미 facts를 읽은 개념(${ids.map(id => `id=${id}`).join(', ')}) 중에 문장과 핵심 구조가 같은 것이 있으면 그 개념으로 cause "tone", 해요체 새 비유를 낸다(usedFact는 그 facts 한 문장을 글자 그대로). 정말 없으면 그대로 cause "none", nodeId null로 답한다. 고친 {"final": {...}} 하나로 다시 답한다.` };
    }
  }
  if (!answer) return null;
  const reasons = [], notes = [], read = [];
  if (!nodeId) {
    // 비유 모양("~로 치면" 또는 닮음 말 + 개념 이름)이 아니면 없음 설명으로 보고 넘긴다
    if (!/로 치면/.test(answer) && !analogyWithoutNode(answer, graph)) return null;
    // 개념 없이 비유를 씀: 원인 none이면 answer는 버려지고(비유 없음), 아니면 검증기가 no-node로 진다. 좋은 비유를 잃지 않게 한 번 되묻는다
    reasons.push('analogy-without-node');
    notes.push('answer를 썼는데 nodeId가 null이에요. 그 비유가 facts를 읽은 개념에서 나왔으면 nodeId에 그 id, usedFact에 그 facts 한 문장을 글자 그대로 넣고, cause는 👎한 비유가 틀린 이유(structure·tag 등)로 고른다. 이 문장에 맞는 개념이 정말 없으면 answer는 빈 문자열이다.');
    return { reasons, read, feedback: `${notes.join(' ')} 고친 {"final": {...}} 하나로 다시 답한다.` };
  }
  const unread = !factsRead.has(nodeId);
  const noFact = !squash(final.usedFact);
  if (unread) reasons.push('unread');
  if (noFact) reasons.push('no-fact');
  if (unread || noFact) {
    read.push(nodeId);
    notes.push(`${unread ? `id=${nodeId}의 facts를 읽지 않고 답했어요.` : 'usedFact가 비었어요.'} ${factsNote(graph, nodeId)}`);
  }
  // 원인 none인데 개념으로 새 비유를 냄: 말풍선에 "맞는 개념이 없었어요" + 새 비유가 함께 보이는 모순
  if (parseDiagnosis(final).cause === 'none') {
    reasons.push('none-with-node');
    notes.push('cause "none"은 맞는 개념이 없을 때만이에요. 새 비유를 내려면 👎한 비유가 왜 틀렸는지 다른 원인(structure·tag 등)을 고르고, 비유할 개념이 정말 없으면 answer는 빈 문자열, nodeId는 null로 답한다.');
  }
  const english = strayEnglish(answer, `${sentence} ${context}`, graph);
  if (english.length) { reasons.push('english'); notes.push(`answer에 영어 낱말(${english.join(', ')})이 섞였어요. 한국어 낱말로 바꾼다.`); }
  if (!reasons.length) return null;
  return { reasons, read, feedback: `${notes.join(' ')} 고친 {"final": {...}} 하나로 다시 답한다.` };
}
const idList = v => (Array.isArray(v) ? v.filter(x => typeof x === 'string') : []);
const num = v => (Number.isFinite(v) ? v : null);

// final → { cause, label }. diagnosis는 { cause } 객체나 원인 문자열
export function parseDiagnosis(final) {
  const d = final?.diagnosis;
  const cause = typeof d === 'string' ? d : isObj(d) && typeof d.cause === 'string' ? d.cause : '';
  const k = cause.trim();
  return Object.hasOwn(DIAGNOSE_CAUSES, k) ? { cause: k, label: DIAGNOSE_CAUSES[k] } : { cause: 'unknown', label: DIAGNOSE_UNKNOWN_TEXT };
}

/**
 * 원래 결과(👎한 결과)의 기록에서 코드가 먼저 본 단서. LLM 진단의 입력이 된다(결정은 LLM이, 증거는 코드가).
 * orig: { evidence, candidates: [{ id, score, tagSim }], grounding: { ok, reason }, ending: { ok }, reason(이유 칩) }
 * @returns {Array<{ cause, text }>}
 */
export function diagnoseHints(orig = {}) {
  const out = [];
  const g = orig.grounding;
  if (g && g.ok === false) {
    if (g.reason === 'number-outside') out.push({ cause: 'number', text: '원래 비유에 근거·원문에 없는 숫자가 있었어요.' });
    else out.push({ cause: 'facts', text: '원래 비유가 고른 개념의 사실과 맞지 않았어요.' });
  }
  if (orig.ending && orig.ending.ok === false) {
    // T-235: 근거 검사를 지났는데 말투만 틀렸으면 원래 비유의 구조는 맞았을 가능성이 크다. 👎한 개념은 못 쓰니
    // 같은 구조인 다른 개념으로 가라고 적는다(T-234 측정 dg10: 같은 구조 개념을 검색으로 보고도 none으로 답함)
    const groundOk = !(g && g.ok === false);
    out.push({ cause: 'tone', text: groundOk
      ? '원래 답이 해요체로 끝나지 않았어요. 근거 검사는 지났으니 원래 비유의 구조는 맞았을 가능성이 커요. 👎한 개념 말고 같은 구조(문장과 같은 방식으로 커지거나·제한하거나·바꾸는)의 다른 개념을 찾아 해요체로 다시 만든다. 그런 개념이 있으면 원인은 tone이고 none이 아니다.'
      : '원래 답이 해요체로 끝나지 않았어요.' });
  }
  const cands = Array.isArray(orig.candidates) ? orig.candidates : [];
  const ev = cands.find(c => c?.id === orig.evidence?.nodeId);
  const tagSim = num(ev?.tagSim);
  if (tagSim !== null && tagSim < TAG_WEAK) out.push({ cause: 'tag', text: `근거 개념의 태그 유사도가 ${tagSim.toFixed(2)}로 낮았어요.` });
  const scores = cands.map(c => num(c?.score)).filter(v => v !== null).sort((a, b) => b - a);
  if (scores.length >= 2 && scores[0] - scores[1] < MARGIN_SMALL) out.push({ cause: 'structure', text: `1·2위 후보 점수 차이가 ${(scores[0] - scores[1]).toFixed(3)}로 작았어요.` });
  // 이유 칩은 단서에 넣지 않는다(T-234: T-221 측정에서 칩 단서가 거의 그대로 원인이 됐다). 프롬프트에 따로, 확인할 것으로 보인다
  return out;
}

// 프롬프트·되묻기 규칙 판(평가 캐시 키에 넣는다. 프롬프트나 되묻기 규칙을 바꾸면 올린다)
export const DIAGNOSE_PROMPT_VERSION = 'T-237';
// 숨기지 않고 고칠 기회만 주는 되묻기 횟수 상한(T-234, 이어 묻기 FOLLOWUP_MAX_CORRECTIONS와 같은 생각). 검증 시도 수에는 세지 않는다
export const DIAGNOSE_MAX_CORRECTIONS = 1;

// 사용자 글 끝의 순서 안내(T-234, 이어 묻기 T-224 firstStepNote에서 옮김). 진단은 늘 "다른 개념"을 찾는 일이라
// 첫 행동 예시는 👎한 개념을 exclude에 넣은 search_graph다(결과에 facts가 함께 와서 한 번에 읽는다)
function diagnoseStepNote(excludedIds = []) {
  const example = `{"action": "search_graph", "args": {"text": "<문장의 핵심 구조>", "exclude": ${JSON.stringify(excludedIds)}}}`;
  return [
    '[순서] 1) facts를 읽는 도구 호출 → 2) 증거로 원인을 고르고, 읽은 facts로 final. 개념으로 답하려면 [지금까지]에 그 개념의 facts가 나오기 전에는 final을 내지 않는다.',
    `facts를 아직 읽지 않았다면 이번 답은 이런 모양이다: ${example}`,
    '맞는 개념이 없다고 판단할 때만 도구 없이 바로 final(cause "none", nodeId null)을 낸다.'
  ].join('\n');
}

// 시스템·사용자 프롬프트. 후보 사실은 싣지 않는다(도구로 읽는다).
// T-234: 이어 묻기(T-222·T-224)의 "답 전에 facts 읽기"·usedFact 글자 그대로·"맞는 개념 없음" 기준과 예시를 옮겼다.
// 이유 칩은 단서 목록에서 빼 따로 보이고, 증거로 확인하라고 적는다(칩과 다른 원인을 골라도 된다). 예시는 관심사와 상관없는 구조
export function buildDiagnosePrompt({ domain, analogyPrefix, payload = {}, orig = {}, rerun = null, excluded = [], candidates = [], hints = [], maxSteps = DIAGNOSE_MAX_STEPS }) {
  const prefix = diagnosePrefix({ domain, analogyPrefix });
  const system = [
    `너는 사용자가 👎한 "${domain}" 비유가 왜 틀렸는지 진단하고, 다른 개념이나 다른 각도로 더 나은 비유를 다시 만드는 도우미다.`,
    '매 차례 JSON 객체 하나만 글자로 출력한다. 함수 호출 기능은 쓰지 않는다. 설명·코드블록 없이 둘 중 하나다.',
    '{"action": "<도구 이름>", "args": {...}}',
    '{"final": {"diagnosis": {"cause": "<원인>"}, "answer": string, "nodeId": string|null, "usedFact": string}}',
    '원인(cause)은 다음 중 하나다:',
    ...Object.entries(CAUSE_HELP).map(([k, t]) => `- "${k}": ${t}`),
    '도구:',
    '- get_node_facts {"nodeId": string}: 개념의 사실(facts)·태그·연결',
    '- search_graph {"text": string, "exclude": [nodeId]}: 글과 구조가 비슷한 개념 찾기(exclude는 뺄 개념). 결과에 facts가 함께 온다',
    '- search_by_tag {"tagId": string, "exclude": [nodeId]}: 그 추상 태그를 가진 개념. 결과에 facts가 함께 온다',
    '원인 진단 규칙:',
    '1. 원인은 증거로 고른다. 증거는 [코드가 본 단서](원래 결과의 근거 검사·끝맺음·점수 기록)와 도구로 읽은 facts다.',
    '2. [사용자가 고른 이유]는 사용자의 느낌이라 틀릴 수 있다. 증거로 확인하고, 증거가 가리키는 원인이 다르면 그 원인을 고른다. 예: 이유가 "비유가 억지예요"여도 문장에 맞는 개념이 그래프에 없으면 "none", 원래 비유가 해요체가 아니었으면 "tone", 근거에 없는 숫자가 들어갔으면 "number"다.',
    '3. 단서 중 근거 검사(숫자·사실)와 끝맺음은 코드가 확인한 기록이다. 그 단서가 있으면 그 원인부터 본다. 점수 차·태그 유사도 단서는 약한 신호다.',
    '근거 규칙:',
    `4. ${domain} 개념으로 새 비유를 쓰려면 먼저 그 개념의 facts를 도구로 읽는다. 이번에 facts를 읽지 않은 개념은 nodeId로 쓰지 않는다. 후보 목록의 이름만 보고 답하지 않는다.`,
    '5. 쓰지 말 개념(사용자가 👎한 개념)은 nodeId로 쓰지 않는다. 후보 개념이나 도구로 찾은 개념만 쓴다.',
    '6. usedFact는 도구 결과 facts 배열의 문장 하나를 글자 그대로 복사한다. 줄이거나 바꿔 쓰거나 합치지 않는다. 개념 이름은 사실이 아니다.',
    `7. answer의 ${domain} 내용은 도구 결과 facts에 있는 것만 쓴다. 근거에 없는 수치, 이름, 규칙을 지어내지 않는다.`,
    '"맞는 개념 없음" 기준:',
    '8. 문장의 핵심 구조(무엇이 무엇을 제한하거나, 키우거나, 바꾸거나, 조건으로 거는지)가 개념의 facts와 구체적으로 같을 때만 비유한다. 낱말이 겹치거나 "정해진 조건", "과정", "특별한 장소", "각자 역할", "꾸준히 해야 함" 같은 두루뭉술한 공통점은 맞는 개념이 아니다.',
    '   - 없음인 예: 날짜·시간·장소 안내(회의는 화요일 3층에서 열린다), 사물·동물의 성질 묘사(펭귄은 날지 못한다), 생활 수칙(찬물에 손세탁), 단순한 행동(기사가 길을 안내했다).',
    '   - 있음인 예: 다시 하려면 정해진 시간을 기다려야 하는 제한, 실패하면 가진 것을 잃는 위험을 감수하는 시도, 많이 풀릴수록 값이 떨어지는 재화.',
    '   없으면 cause는 "none", answer는 빈 문자열, nodeId는 null, usedFact는 빈 문자열이다. 억지 비유는 틀린 설명보다 나쁘다. 더 맞는 개념을 찾아 새 비유를 내면 cause는 "none"이 아니다(👎한 개념이 왜 안 맞았는지를 고른다).',
    '말투와 한도:',
    `9. answer는 "${prefix}"로 시작하는 해요체(~요) 1~2문장, 150자 안쪽. ~습니다·~다로 끝내지 않는다.`,
    `10. 같은 도구를 같은 인자로 두 번 부르지 않는다. search_graph·search_by_tag 결과에는 facts가 이미 있으니 그 개념을 get_node_facts로 다시 읽지 않는다. 최대 ${maxSteps}차례 안에 final을 낸다. 보통은 facts 읽기 한 번 뒤 바로 final이다.`,
    '11. [검증 실패]가 오면 그 이유를 고쳐 final을 다시 낸다.',
    '12. 커뮤니티 멸칭이나 실존 인물 이름·별명은 쓰지 않는다.'
  ].join('\n');
  const cand = candidates.map(c => `- id=${c.id} | ${c.label}${c.score != null ? ` | 점수 ${c.score}` : ''}${c.tag ? ` | 태그: ${c.tag.label} (id=${c.tag.id})` : ''}`);
  const ex = excluded.map(e => (typeof e === 'string' ? `id=${e}` : `id=${e.id} | ${e.label}`)).join(', ');
  const exIds = excluded.map(e => (typeof e === 'string' ? e : e.id));
  const user = [
    `페이지 제목: ${payload.pageTitle || '(제목 없음)'}`,
    payload.context ? `앞 문장: ${payload.context}` : '',
    `설명할 문장: ${payload.sentence}`,
    payload.word ? `커서가 가리킨 단어: ${payload.word}` : '',
    '',
    '[👎한 결과]',
    orig.meaning ? `쉬운 뜻: ${orig.meaning}` : '',
    `👎한 비유: ${orig.analogy || '(없음)'}`,
    orig.evidence?.nodeId ? `근거 개념: id=${orig.evidence.nodeId} | ${orig.evidence.nodeLabel || ''}` : '',
    ex ? `쓰지 말 개념: ${ex}` : '',
    rerun?.analogy ? `다시 만든 비유: ${rerun.analogy}${rerun.evidence?.nodeId ? ` (id=${rerun.evidence.nodeId})` : ''}` : '',
    cand.length ? '후보 개념:' : '',
    ...cand,
    hints.length ? '[코드가 본 단서]' : '',
    ...hints.map(h => `- ${h.text} (원인 후보: ${h.cause})`),
    `[사용자가 고른 이유] ${REASON_TEXT[orig.reason] ? `${REASON_TEXT[orig.reason]} (증거로 확인할 것, 틀릴 수 있다)` : '(고르지 않음)'}`,
    '',
    '증거로 원인을 하나 고르고, 다른 개념이나 다른 각도로 더 맞는 비유를 만든다. 맞는 개념이 없으면 억지로 만들지 않는다.',
    '',
    diagnoseStepNote(exIds)
  ].filter(s => s !== '').join('\n');
  return { system, user };
}

/**
 * 검증기. allowed = 후보 ∪ 이번 실행에서 도구로 본 노드, excluded = 👎한 개념.
 * 돌려주는 값: { ok, reason?, feedback?, rejected?, grounding?, blocked?, value? }
 *   value(통과): { diagnosis, analogy, evidence, grounding }
 *   feedback: 다음 차례에 붙일 실패 이유(LLM용), rejected: 말풍선에 보일 숨김 문구(기존 문구)
 */
export function verifyDiagnosis({ final, graph, allowed, excluded = new Set(), sentence, context, blocklist = [] }) {
  const diagnosis = parseDiagnosis(final);
  const answer = typeof final?.answer === 'string' ? final.answer.trim() : '';
  const nodeId = typeof final?.nodeId === 'string' && final.nodeId ? final.nodeId : null;
  const fail = (reason, feedback, rejected, extra = {}) => ({ ok: false, reason, feedback, rejected, diagnosis, ...extra });
  if (!nodeId) {
    if (diagnosis.cause === 'none') return { ok: true, value: { diagnosis, analogy: '', evidence: null, grounding: null } };
    return fail('no-node', '새 비유에는 nodeId(후보나 도구로 본 개념)가 있어야 해요. 맞는 개념이 없으면 cause "none", nodeId null로 답한다.', REJECTED_TEXT);
  }
  if (!answer) return fail('format', 'answer가 비었어요. 새 비유를 answer에 쓴다.', FORMAT_REJECTED_TEXT);
  if (excluded.has(nodeId)) return fail('excluded', `사용자가 👎한 개념(id=${nodeId})은 쓰지 않는다. 다른 개념을 고른다.`, EXCLUDED_REJECTED_TEXT);
  const allow = new Set([...allowed].filter(id => !excluded.has(id)));
  const f = finalizeAnswer({ final: { answer, nodeId, usedFact: final.usedFact }, graph, allowed: allow, sentence, context, blocklist });
  if (f.rejected === REJECTED_TEXT) return fail('rule1', '후보나 도구 결과에 없는 개념이에요(규칙 1). 후보 개념이나 도구로 본 개념만 쓴다.', REJECTED_TEXT);
  if (f.grounding && !f.grounding.ok) {
    const fb = f.grounding.reason === 'number-outside'
      ? 'answer에 facts·원문에 없는 숫자가 있어요. 숫자를 빼거나 facts의 숫자만 쓴다.'
      : 'usedFact가 그 개념 facts에 글자 그대로 없어요. facts 문장 하나를 그대로 옮긴다.';
    // T-234: 그 개념 facts를 실어 되묻는다(이어 묻기 followupProblems처럼). 다시 도구를 부르지 않아도 글자 그대로 옮길 수 있다
    return fail('grounding', `${fb} ${factsNote(graph, nodeId)}`, f.rejected, { grounding: f.grounding, read: [nodeId] });
  }
  if (f.blocked) return fail('blocked', '쓰면 안 되는 표현이 섞였어요. 다른 말로 다시 쓴다.', f.rejected, { blocked: f.blocked });
  if (f.rejected) return fail('format', '답을 읽지 못했어요. 정한 형식으로 다시 쓴다.', f.rejected);
  // 말투(T-237): 앞머리 문구와 끝맺음은 함께 알려 고칠 차례 한 번에 둘 다 고치게 한다
  const prefix = diagnosePrefix(graph);
  const style = [], notes = [];
  if (!squash(answer).startsWith(squash(prefix))) { style.push('prefix'); notes.push(`answer는 "${prefix}"로 시작한다. 비슷한 줄임말이나 다른 문구로 시작하지 않는다.`); }
  if (endingIssues({ analogy: answer }).length) {
    style.push('ending');
    notes.push('answer의 모든 문장을 해요체(~요)로 끝낸다. ~습니다·~니다·~다로 끝내지 않는다. facts 문장의 끝맺음(~니다·~다)을 따라 쓰지 말고 "커집니다" → "커져요", "같습니다" → "같아요"처럼 바꾼다. usedFact는 글자 그대로 둔다.');
  }
  if (style.length) return fail(style.join(','), notes.join(' '), style[0] === 'prefix' ? PREFIX_REJECTED_TEXT : ENDING_REJECTED_TEXT);
  return { ok: true, value: { diagnosis, analogy: f.answer, evidence: f.evidence, grounding: f.grounding } };
}

/**
 * 에이전트 3: 👎 교정 진단. 상한 5단계·LLM 4회·검증 2회.
 * - payload: { sentence, word, context, pageTitle } (호버와 같은 범위)
 * - orig: 👎한 결과 { meaning, analogy, evidence, candidates, grounding, ending, reason }
 * - rerun: 👎 직후 빠른 다시 비유 결과 { analogy, evidence } (선택)
 * - downNodeIds: 👎한 개념 id(쓰지 말 개념)
 * - ask·searchGraph·budget 주입(이어 묻기와 같은 하루 상한을 함께 센다)
 * 돌려주는 값: { diagnosis, analogy, evidence, rejected, note, stopText, capped, found, debug }
 */
export async function runDiagnose({ graph, payload, orig = {}, rerun = null, downNodeIds = [], ask, searchGraph, blocklist = [], budget = null, maxSteps = DIAGNOSE_MAX_STEPS, maxCalls = DIAGNOSE_MAX_CALLS, maxVerifies = DIAGNOSE_MAX_VERIFIES }) {
  const inGraph = id => graph.nodes.find(n => n.id === id) || null;
  const excludedIds = new Set(idList(downNodeIds).filter(inGraph));
  const excluded = [...excludedIds].map(id => ({ id, label: inGraph(id).label }));
  const candidates = (Array.isArray(orig.candidates) ? orig.candidates : [])
    .filter(c => typeof c?.id === 'string' && inGraph(c.id) && !excludedIds.has(c.id))
    .map(c => {
      const n = inGraph(c.id);
      const tagId = typeof c.tagId === 'string' && (n.tags || []).includes(c.tagId) ? c.tagId : (n.tags || [])[0];
      const tag = tagId ? graph.tags.find(t => t.id === tagId) : null;
      return { id: n.id, label: n.label, score: num(c.score) !== null ? Math.round(c.score * 1000) / 1000 : null, tag: tag ? { id: tag.id, label: tag.label } : null };
    });
  const hints = diagnoseHints(orig);
  // 말투만 틀린 결과: 끝맺음 단서는 있고 근거 단서는 없으며 사용자가 "맞는 개념이 없어요"를 고르지 않음(T-235)
  const toneOnly = hints.some(h => h.cause === 'tone') && !hints.some(h => h.cause === 'facts' || h.cause === 'number') && orig.reason !== 'none';
  const seen = new Set();
  const factsRead = new Set();
  const tools = makeFollowupTools({ graph, searchGraph, seen, factsRead });
  const { system, user } = buildDiagnosePrompt({ domain: graph.domain, analogyPrefix: graph.analogyPrefix, payload, orig, rerun, excluded, candidates, hints, maxSteps });
  // 검증기: 숨기는 검사(verifyDiagnosis)는 그대로. 지면 실패 이유(근거 실패면 그 개념 facts까지)를 실어 다시 묻는다(maxVerifies에 셈).
  // 지나면 고칠 기회 되묻기(diagnoseProblems: facts 안 읽음·usedFact 빔·영어 낱말)를 한 번만, 시도 수에 세지 않고(soft) 한다(T-234)
  let corrections = 0, passed = null;
  const verify = async (final, { stepsLeft = 1, callsLeft = 1 } = {}) => {
    const v = verifyDiagnosis({
      final, graph, allowed: new Set([...candidates.map(c => c.id), ...seen]), excluded: excludedIds,
      sentence: payload.sentence, context: payload.context, blocklist
    });
    for (const id of v.read || []) { factsRead.add(id); seen.add(id); }
    if (!v.ok) return v;
    // 되물을 차례가 없으면 그대로 통과(되묻다 상한에 닿아 답을 잃지 않게)
    if (corrections >= DIAGNOSE_MAX_CORRECTIONS || stepsLeft < 1 || callsLeft < 1) return v;
    const p = diagnoseProblems({ final, graph, factsRead, sentence: payload.sentence, context: payload.context, toneOnly });
    if (!p) return v;
    corrections++;
    passed = v; // 숨김 검사를 지난 답. 고친 답이 검증에 지면 이것을 보인다
    for (const id of p.read) { factsRead.add(id); seen.add(id); }
    return { ok: false, soft: true, reason: p.reasons.join(','), feedback: p.feedback, diagnosis: v.diagnosis };
  };
  const run = await runAgent({ system, user, tools, ask, maxSteps, maxCalls, budget, verify, maxVerifies, reserveCalls: DIAGNOSE_RESERVE_CALLS });
  const found = [...seen].map(id => inGraph(id)?.label).filter(Boolean);
  const debug = { trace: run.trace, calls: run.calls, steps: run.steps, stop: run.stop, hints: hints.map(h => h.cause), corrections, promptVersion: DIAGNOSE_PROMPT_VERSION };
  if (run.lastFinal) debug.chip = chipCheck(run.lastFinal, orig.reason);
  const v = run.verified;
  if (v?.grounding) debug.grounding = v.grounding;
  if (v?.blocked) debug.blocked = v.blocked;
  // 되묻기 뒤 답이 숨김 검사에 졌거나 상한에 닿았으면, 되묻기 전에 이미 숨김 검사를 지난 답을 보인다(T-234, 규칙 1·근거·금칙어는 지났다)
  const okV = run.final && v?.ok ? v : passed;
  if (okV && !(run.final && v?.ok)) debug.keptBeforeCorrection = true;
  if (okV) {
    const r = okV.value;
    return { diagnosis: r.diagnosis, analogy: r.analogy, evidence: r.evidence, rejected: null, note: r.analogy ? null : DIAGNOSE_NONE_TEXT, stopText: null, capped: false, found, debug };
  }
  const capped = run.stop === 'daily-cap';
  const reason = run.stop === 'verify' ? '검증을 통과한 비유를 만들지 못했어요.' : STOP_REASON[run.stop] || '';
  const stopText = capped && run.calls === 0 ? DIAGNOSE_CAP_TEXT : `${AGENT_STOP_TEXT} ${capped ? DIAGNOSE_CAP_TEXT : reason}`.trim();
  if (run.error) debug.error = run.error.slice(0, 200);
  return {
    diagnosis: run.lastFinal ? parseDiagnosis(run.lastFinal) : null,
    analogy: '', evidence: null, rejected: v && !v.ok ? v.rejected || null : null, note: null,
    stopText, capped, found, debug
  };
}

const isUserNode = n => n && (n.source === 'user' || String(n.id).startsWith('u:'));

/**
 * 새 비유 뒤에 보일 쓰기 제안 하나. 쓰기는 사용자가 눌러야만 background가 한다.
 * - { kind: 'pin', nodeId, tagId }: 그 문장을 이 개념으로 고정(피드백 층 pick, 로그아웃이어도 된다, 규칙 3 예외)
 * - { kind: 'example', nodeId, tagId, tagLabel, text }: 로그인 + 내 노드 + 내 태그(공통 태그 id 아님)이고
 *   corrections.js 거름(가림·길이·금칙어·중복)을 지날 때만. text는 가린 문장(넣을 예문 미리보기)
 * - null: 그래프에 없는 노드
 */
export function diagnoseAction({ graph, nodeId, tagId = null, sentence, loggedIn = false, commonTagIds = new Set(), blockTerms = [] }) {
  const node = (graph?.nodes || []).find(n => n.id === nodeId);
  if (!node) return null;
  const tags = node.tags || [];
  const tag = tagId && tags.includes(tagId) ? tagId : tags[0] || null;
  const pin = { kind: 'pin', nodeId: node.id, tagId: tag };
  if (!loggedIn || !isUserNode(node) || !tag || commonTagIds.has(tag)) return pin;
  const t = (graph.tags || []).find(x => x.id === tag);
  if (!t || t.source !== 'user') return pin;
  const { accepted } = toExampleCandidates([{ sentence, tagId: tag, nodeId: node.id, ts: 0 }], { blockTerms, existingExamples: { [tag]: t.examples || [] } });
  if (!accepted.length) return pin;
  return { kind: 'example', nodeId: node.id, tagId: tag, tagLabel: t.label || tag, text: accepted[0].text };
}

/**
 * 진단 말풍선의 기본 버튼(T-234). background가 회귀 확인(action.impact) 뒤 action에 붙인다.
 * - pin 제안: 고정 하나
 * - example 제안: 예문이 다른 문장 결과를 바꾸거나(impact.changed > 0) 회귀 확인을 못 했으면(impact 없음)
 *   기본은 "고정만"이고 예문은 한 번 더 눌러야 한다(T-221: 예문 한 줄이 다른 문장 1위 20개를 바꾸고 정답 6개를 잃었다).
 *   바꾸는 문장이 없으면 지금처럼 "고정하고 예문으로 넣기" 하나
 * @returns {{ defaultKind: 'pin'|'example', confirmExample: boolean }}
 */
export function actionDefaults(action) {
  if (action?.kind !== 'example') return { defaultKind: 'pin', confirmExample: false };
  const changed = action.impact ? action.impact.changed || 0 : null;
  if (changed === 0) return { defaultKind: 'example', confirmExample: false };
  return { defaultKind: 'pin', confirmExample: true };
}
