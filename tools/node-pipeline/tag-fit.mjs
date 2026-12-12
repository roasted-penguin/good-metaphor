// 노드 파이프라인(T-197) 태그 적합성 검사: 후보의 태그마다 "이 개념의 사실이 정말 그 태그의 구조를 드러내는가"를 LLM에 묻는다.
// T-195 관문에서 대안 정답 후보 17줄 중 14줄이 LLM no였다(예: 염색 개편 → random_reroll). 억지 태그가 관문까지 가면
// 같은 태그 문장의 1위·여유를 흔들어 회귀로 빠지거나 메인 확인 줄만 늘린다. 그래서 check 단계에서 먼저 거른다.
//
// 판정(직접 정함, T-197):
//   - 후보 하나에 LLM 한 번(태그 여러 개를 한 번에 묻고 태그마다 yes/no + 한 문장 이유). 태그마다 따로 부르면 무료 한도를 2배 쓴다
//   - 기준 자료는 tags.json의 desc + examples(다른 분야 예문). 사실에 없는 내용을 보태지 않고, 겉 낱말이 아니라 구조로 본다
//   - no인 태그는 뺀다(확인 사유 tagFitDropped). 남은 태그가 없으면 실패(tagFitNone)
//   - 답이 없거나 꼴이 틀린 태그, 호출 상한·LLM 오류로 못 물은 후보는 태그를 그대로 두고 확인 사유 tagFitPending(다음 실행에 캐시로 이어 감)
//   - 이미 실패한 후보는 묻지 않는다(한도 아끼기)
//
// 두 제공자 판정(T-253): 같은 후보에 Gemini yes, NVIDIA no처럼 제공자마다 답이 달랐다(T-250 쿠폰 도장·여름 메뉴·푸드트럭).
// 그래서 제공자 하나를 고정하지 않고, 쓸 수 있는 제공자 두 곳(judges 순서, 캐시에 답이 있는 쪽 먼저)에 묻는다.
//   - 태그마다: 둘 다 yes면 yes, 둘 다 no면 no(뺌), 한쪽만 yes면 split(태그는 남기고 확인 tagFitSplit, 메인 판정)
//   - 한쪽이 그 태그를 빠뜨리면 unknown(tagFitPending)
//   - 429·호출 상한인 제공자는 그 뒤 후보에 묻지 않고 다음 제공자로 두 곳을 채운다. 오류·답 꼴 틀림은 그 후보만 다음 제공자로
//   - 한 곳만 답했으면 그 판정을 쓰고 "단일 제공자" 메모(tagFit.single, 사유 줄 notes)
// 순수 함수 + 주입한 complete(system, user) → 답 글. 캐시·호출 수는 cli의 cachedComplete가 맡는다.

// 프롬프트·답 읽기는 확장 도우미(T-225)와 같이 쓰는 순수 함수라 확장 lib에 둔다
import { buildTagFitPrompt, parseTagFit, TAG_FIT_RULES } from '../../extension/lib/node-checks.js';
export { buildTagFitPrompt, parseTagFit, TAG_FIT_RULES };

// 한도 초과 표시(cachedComplete가 상한을 넘는 새 호출에서 던진다)
export class BudgetError extends Error {
  constructor() { super('호출 상한'); this.budget = true; }
}

const statusOf = r => (r.fails.length ? 'fail' : r.warns.length ? 'warn' : 'pass');
const addWarn = (r, k) => { if (!r.warns.includes(k)) r.warns.push(k); };

// 제공자별 답을 태그 하나의 판정으로 합친다(둘 다 같아야 yes·no, 갈리면 split, 빠진 답이 있으면 unknown)
function combine(answers) {
  const vs = answers.map(a => a.verdict);
  if (vs.includes('yes') && vs.includes('no')) return 'split';
  if (vs.every(v => v === 'yes')) return 'yes';
  if (vs.every(v => v === 'no')) return 'no';
  return 'unknown';
}

/**
 * 검사 결과(checkBatch)에 태그 적합성을 더한다. 결과 객체를 고쳐 그대로 돌려준다
 * @param {Array} results  checkBatch 결과
 * @param {{ judges?: Array<{ id: string, model?: string, complete: Function, has?: Function }>, need?: number,
 *   complete?: (system, user) => Promise<string>, tags: Array, model?: string, log?: Function }} opts
 *   judges: 판정 제공자 목록(T-253). 후보마다 need(기본 2)곳의 답을 모은다. has(system, user)가 true면(캐시) 먼저 쓴다
 *   complete만 주면 제공자 하나(need 1, 예전 동작)
 *   complete가 BudgetError를 던지거나 429면 그 제공자는 멈추고, 모든 제공자가 멈추면 나머지는 pending
 * @returns {Promise<{ asked: number, yes: number, no: number, split: number, failed: number, pending: number, single: number }>}
 */
export async function applyTagFit(results, { judges, need, complete, tags, model = '', log = () => {} }) {
  if (!judges) { judges = [{ id: model || 'llm', model, complete }]; need ??= 1; }
  need ??= 2;
  const byId = new Map((tags || []).map(t => [t.id, t]));
  const stat = { asked: 0, yes: 0, no: 0, split: 0, failed: 0, pending: 0, single: 0 };
  const stopped = new Map(); // 제공자 id → 멈춘 까닭('429'·'호출 상한')
  const pend = (r, note) => {
    r.tagFit = { status: 'pending', ...(note ? { note } : {}), verdicts: [] };
    addWarn(r, 'tagFitPending');
    r.status = statusOf(r);
    stat.pending++;
  };
  for (const r of results) {
    if (r.status === 'fail' || !r.node?.tags?.length) continue;
    const ids = r.node.tags.filter(id => byId.has(id));
    const { system, user } = buildTagFitPrompt({ node: r.node, tags: ids.map(id => byId.get(id)) });
    const live = judges.filter(j => !stopped.has(j.id));
    // 캐시에 답이 있는 제공자 먼저(재실행 때 새 호출을 줄인다), 나머지는 주어진 순서
    const order = [...live.filter(j => j.has?.(system, user)), ...live.filter(j => !j.has?.(system, user))];
    const answered = [];
    const misses = [];
    for (const j of order) {
      if (answered.length >= need) break;
      let answer;
      try { answer = await j.complete(system, user); }
      catch (e) {
        if (e.budget) { stopped.set(j.id, '호출 상한'); continue; }
        log(`태그 적합성 LLM 실패 ${j.id} ${r.node.id}: ${String(e.message || e).slice(0, 80)}`);
        if (e.status === 429) stopped.set(j.id, '429');
        else misses.push(`${j.id} LLM 오류`);
        continue;
      }
      const got = parseTagFit(answer, ids);
      if (!got) { misses.push(`${j.id} 답 꼴 틀림`); continue; }
      answered.push({ judge: j, got });
    }
    // 못 쓴 제공자와 까닭(멈춘 제공자는 모두, 이 후보에서 실패한 제공자 포함)
    const why = [...[...stopped].map(([id, k]) => `${id} ${k}`), ...misses];
    if (!answered.length) {
      // 제공자가 하나뿐이면 예전처럼 까닭만('429'·'호출 상한')
      pend(r, judges.length === 1 ? (stopped.get(judges[0].id) || misses[0]?.split(' ').slice(1).join(' ')) : why.join(', '));
      continue;
    }
    stat.asked++;
    const verdicts = ids.map(id => {
      const by = answered.map(a => ({ judge: a.judge.id, ...(a.got.get(id) || { verdict: 'unknown', reason: '' }) }));
      if (need === 1) return { id, verdict: by[0].verdict, reason: by[0].reason, by };
      return { id, verdict: combine(by), reason: by.filter(b => b.reason).map(b => `${b.judge}: ${b.reason}`).join(' / '), by };
    });
    const count = v => verdicts.filter(x => x.verdict === v).length;
    stat.yes += count('yes');
    stat.no += count('no');
    stat.split += count('split');
    r.tagFit = { status: 'done', model: answered.map(a => a.judge.model).filter(Boolean).join(', '), judges: answered.map(a => ({ id: a.judge.id, model: a.judge.model })), verdicts };
    if (answered.length < need) {
      const one = answered[0].judge.id;
      r.tagFit.single = true;
      r.tagFit.note = `단일 제공자(${one})${why.length ? `: ${why.join(', ')}` : ''}`;
      r.notes = [...(r.notes || []), `태그 적합성 ${r.tagFit.note}`];
      stat.single++;
    }
    const keep = verdicts.filter(v => v.verdict !== 'no').map(v => v.id);
    if (keep.length < ids.length) {
      addWarn(r, 'tagFitDropped');
      r.node = { ...r.node, tags: keep };
    }
    if (count('split')) addWarn(r, 'tagFitSplit');
    if (count('unknown')) addWarn(r, 'tagFitPending');
    if (!keep.length) { r.fails.push('tagFitNone'); stat.failed++; }
    r.status = statusOf(r);
  }
  return stat;
}
