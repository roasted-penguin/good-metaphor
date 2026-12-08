// 출처 정책 판정의 순수 함수(D-8, ADR 0016). 정책 원본은 data/common/source-policy.json 한 곳이다.
// 확장(말풍선 출처 줄, T-214)과 tools/source-policy.mjs(그래프 테스트·노드 파이프라인)가 같이 쓴다.
// 이 파일은 정책 객체를 인자로 받기만 하고 파일을 읽지 않는다(서비스 워커·Node 어디서나 돈다).

const hostMatch = (rule, host) => (rule.host ? host === rule.host : rule.suffix ? host.endsWith(rule.suffix) : false);
const pathMatch = (rule, path) => !rule.paths || rule.paths.some(p => path.startsWith(p));

/**
 * 출처 주소 하나를 관심사 정책(rules = policy.interests[관심사])으로 분류한다.
 * @returns {{ kind: 'official', site: 'official' } | { kind: 'community', site: string, label: string } | null}
 *   https가 아니거나 정책 밖이면 null. label은 정책의 사이트 이름(없으면 site id)
 */
export function classifyWithRules(url, rules) {
  let u;
  try { u = new URL(url); } catch { return null; }
  if (u.protocol !== 'https:' || !rules) return null;
  if ((rules.official || []).some(r => hostMatch(r, u.hostname) && pathMatch(r, u.pathname))) return { kind: 'official', site: 'official' };
  const c = (rules.community || []).find(r => hostMatch(r, u.hostname) && pathMatch(r, u.pathname));
  return c ? { kind: 'community', site: c.site, label: c.label || c.site } : null;
}

export function isOfficialHostWithRules(host, rules) {
  return (rules?.official || []).some(r => hostMatch(r, host));
}

/**
 * 말풍선 출처 줄(T-214). 공통 노드가 커뮤니티 출처(sourceKind: community)일 때만 값이 있다.
 * @param {object} node      그래프 노드(sources, sourceKind, source)
 * @param {object|null} policy  source-policy.json 전체(못 읽었으면 null)
 * @param {string|null} interest 공통 관심사 id(graph.sources.common.id)
 * @returns {{ kind: 'community', sites: string[], official: boolean, text: string } | null}
 *   sites: 정책에 있는 커뮤니티 사이트 이름(중복 없이 출처 순서), official: 공식 출처도 함께 있는지,
 *   text: 말풍선 한 줄(콘텐츠 스크립트는 모듈을 못 써서 여기서 만든다). 정책을 못 읽으면 sites는 빈 배열(문구만 보인다)
 */
export function communitySourceNote(node, policy, interest) {
  if (!node || node.sourceKind !== 'community' || (node.source && node.source !== 'common')) return null;
  const rules = interest ? policy?.interests?.[interest] : null;
  const classes = (Array.isArray(node.sources) ? node.sources : []).map(u => classifyWithRules(u, rules)).filter(Boolean);
  const sites = [...new Set(classes.filter(c => c.kind === 'community').map(c => c.label))];
  const note = { kind: 'community', sites, official: classes.some(c => c.kind === 'official') };
  return { ...note, text: sourceNoteText(note) };
}

/**
 * 결과의 evidence에 출처 줄을 붙인 새 결과(로컬·서버 경로 공통). 커뮤니티 출처가 아니면 결과를 그대로 돌려준다
 */
export function withSourceNote(result, graph, policy) {
  const ev = result?.evidence;
  if (!ev?.nodeId) return result;
  const node = (graph?.nodes || []).find(n => n.id === ev.nodeId);
  const note = communitySourceNote(node, policy, graph?.sources?.common?.id ?? null);
  return note ? { ...result, evidence: { ...ev, sourceNote: note } } : result;
}

/**
 * 말풍선에 보일 한 줄. 예: "커뮤니티에서 확인한 사실이에요 · 나무위키·인벤",
 * 공식 출처도 있으면 "공식 자료와 커뮤니티에서 확인한 사실이에요 · 나무위키"
 */
export function sourceNoteText(note) {
  if (note?.kind !== 'community') return '';
  const head = note.official ? '공식 자료와 커뮤니티에서 확인한 사실이에요' : '커뮤니티에서 확인한 사실이에요';
  return head + (note.sites?.length ? ' · ' + note.sites.join('·') : '');
}
