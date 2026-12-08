// 커뮤니티 후보 수동 초안 도우미(T-214, D-8, ADR 0016)의 순수 부분.
// 주소를 출처 정책으로 판정하고, 사람이 채울 사실 후보 틀(노드 파이프라인 수동 초안 파일 꼴)을 만든다.
// 페이지는 가져오지도 저장하지도 않는다(D-5: 원문 저장 금지). 사실은 사람이 직접 읽고 우리 문장으로 쓴다.
import { classifyWithRules } from '../extension/lib/source-policy.js';

// 이 기기 날짜(검수 날짜 verifiedAt과 같은 꼴 YYYY-MM-DD)
const ymd = t => { const d = new Date(t); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };

/**
 * 주소 하나 판정
 * @returns {{ ok: true, url, kind, site, label } | { ok: false, url, reason, detail }}
 *   reason: invalid(주소 아님) · notHttps · refused(robots·약관으로 받지 않는 사이트) · pathNotAllowed(정책 사이트지만 받는 경로 밖) · notInPolicy
 */
export function judgeUrl(url, policy, interest) {
  let u;
  try { u = new URL(url); } catch { return { ok: false, url, reason: 'invalid', detail: '주소 꼴이 아니에요.' }; }
  if (u.protocol !== 'https:') return { ok: false, url, reason: 'notHttps', detail: 'https 주소만 받아요.' };
  const refused = (policy.refused || []).find(r => r.host === u.hostname);
  if (refused) return { ok: false, url, reason: 'refused', detail: `받지 않는 사이트예요(${refused.reason}, ${refused.checkedAt} 확인).` };
  const rules = policy.interests?.[interest];
  if (!rules) return { ok: false, url, reason: 'notInPolicy', detail: `출처 정책에 없는 관심사예요: ${interest}` };
  const c = classifyWithRules(u.href, rules);
  if (c) return { ok: true, url: u.href, kind: c.kind, site: c.site, ...(c.label ? { label: c.label } : {}) };
  const sameHost = [...(rules.official || []), ...(rules.community || [])].find(r => (r.host ? r.host === u.hostname : r.suffix && u.hostname.endsWith(r.suffix)));
  if (sameHost?.paths) return { ok: false, url, reason: 'pathNotAllowed', detail: `이 사이트는 ${sameHost.paths.join(', ')} 경로만 받아요.` };
  return { ok: false, url, reason: 'notInPolicy', detail: '출처 정책 밖 사이트예요. 받으려면 ADR 0016 표와 정책 파일을 먼저 고쳐요.' };
}

/**
 * 주소 목록 → 수동 초안 틀. 통과한 주소만 sources에 넣는다
 * needsSecondSource: 커뮤니티 출처가 있는데 공식 1개도, 서로 다른 커뮤니티 사이트 2곳도 없으면 참(교차 확인 규칙)
 * @returns {{ ok: boolean, judged: Array, draft: object|null }}
 */
export function buildCommunityDraft(urls, { policy, interest = 'maplestory', now = Date.now() } = {}) {
  const judged = urls.map(u => judgeUrl(u, policy, interest));
  const good = judged.filter(j => j.ok);
  if (!good.length) return { ok: false, judged, draft: null };
  const official = good.filter(j => j.kind === 'official').length;
  const communitySites = [...new Set(good.filter(j => j.kind === 'community').map(j => j.site))];
  const community = communitySites.length > 0;
  const needsSecondSource = community ? !(official >= 1 || communitySites.length >= 2) : false;
  const today = ymd(now);
  const draft = {
    interest,
    kind: 'manual',
    createdAt: new Date(now).toISOString(),
    pages: [],
    candidates: [{
      id: 'TODO_snake_case_id',
      label: '',
      facts: [],
      tags: [],
      aliases: [],
      edges: [],
      sources: [...new Set(good.map(j => j.url))]
    }],
    dropped: [],
    // 사람이 볼 메모. check·apply는 candidates만 읽는다
    draftNote: {
      sources: good.map(j => ({ url: j.url, kind: j.kind, site: j.site, ...(j.label ? { label: j.label } : {}), retrievedAt: today })),
      sourceKind: community ? 'community' : 'official',
      needsSecondSource,
      reminders: [
        '페이지를 직접 읽고 사실만 우리 문장으로 facts에 2~3개 써요(문장·표를 옮기지 않아요).',
        '본문은 이 파일에도 어디에도 붙여 넣지 않아요. 주소만 남겨요.',
        '자주 바뀌는 수치·가격·확률은 넣지 않아요. 멸칭·실존 인물도 넣지 않아요.',
        ...(needsSecondSource ? ['같은 사실을 말하는 공식 출처 1곳이나 다른 커뮤니티 사이트 1곳을 더 찾아 sources에 넣어요.'] : []),
        ...(interest === 'restaurant' ? ['특정 가게·브랜드 이름은 쓰지 않아요.'] : []),
        'retrievedAt은 실제로 읽은 날짜로 고쳐요. 공식과 어긋나면 공식을 따라요.'
      ]
    }
  };
  return { ok: true, judged, draft };
}
