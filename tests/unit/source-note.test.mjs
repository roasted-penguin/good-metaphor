// T-214: 말풍선 커뮤니티 출처 줄(extension/lib/source-policy.js)과 커뮤니티 후보 수동 초안 도우미(tools/draft-community-lib.mjs)
import test from 'node:test';
import assert from 'node:assert/strict';
import { classifyWithRules, communitySourceNote, withSourceNote, sourceNoteText } from '../../extension/lib/source-policy.js';
import { SOURCE_POLICY, checkNodeSources } from '../../tools/source-policy.mjs';
import { judgeUrl, buildCommunityDraft } from '../../tools/draft-community-lib.mjs';
import { loadInterestGraph } from '../../tools/load-graph.mjs';

const OFF = 'https://maplestory.nexon.com/Guide/N23GameInformation/Articles/412';
const NAMU = 'https://namu.wiki/w/%EB%A9%94%EC%86%8C';
const NAMU2 = 'https://namu.wiki/w/%EC%8A%A4%ED%83%80%ED%8F%AC%EC%8A%A4';
const INVEN = 'https://www.inven.co.kr/board/maple/5974/123';
const node = over => ({ id: 'x', label: 'X', source: 'common', sources: [NAMU, INVEN], sourceKind: 'community', ...over });

/* ───── 출처 줄 ───── */

test('정책 파일: 커뮤니티 항목마다 말풍선 이름(label)이 있다', () => {
  for (const [interest, p] of Object.entries(SOURCE_POLICY.interests)) {
    for (const r of p.community) assert.ok(typeof r.label === 'string' && r.label.trim(), `${interest} ${r.site} label`);
  }
});

test('classifyWithRules: 커뮤니티는 사이트 이름까지, 정책 없음·http는 null', () => {
  const rules = SOURCE_POLICY.interests.maplestory;
  assert.deepEqual(classifyWithRules(NAMU, rules), { kind: 'community', site: 'namuwiki', label: '나무위키' });
  assert.deepEqual(classifyWithRules(OFF, rules), { kind: 'official', site: 'official' });
  assert.equal(classifyWithRules(NAMU, null), null);
  assert.equal(classifyWithRules('http://namu.wiki/w/x', rules), null);
});

test('communitySourceNote: 커뮤니티 노드만, 사이트 이름은 정책에서(중복 없이 출처 순서)', () => {
  assert.deepEqual(communitySourceNote(node(), SOURCE_POLICY, 'maplestory'),
    { kind: 'community', sites: ['나무위키', '인벤'], official: false, text: '커뮤니티에서 확인한 사실이에요 · 나무위키·인벤' });
  assert.deepEqual(communitySourceNote(node({ sources: [OFF, NAMU, NAMU2] }), SOURCE_POLICY, 'maplestory').text,
    '공식 자료와 커뮤니티에서 확인한 사실이에요 · 나무위키');
  // 공식만·사용자 노드·노드 없음은 줄이 없다
  assert.equal(communitySourceNote(node({ sources: [OFF], sourceKind: undefined }), SOURCE_POLICY, 'maplestory'), null);
  assert.equal(communitySourceNote(node({ source: 'user' }), SOURCE_POLICY, 'maplestory'), null);
  assert.equal(communitySourceNote(null, SOURCE_POLICY, 'maplestory'), null);
  // 정책을 못 읽었거나 관심사를 모르면 문구만
  assert.equal(communitySourceNote(node(), null, 'maplestory').text, '커뮤니티에서 확인한 사실이에요');
  assert.deepEqual(communitySourceNote(node(), SOURCE_POLICY, null).sites, []);
});

test('communitySourceNote 식당: 티스토리·브런치 이름', () => {
  const n = node({ sources: ['https://namu.wiki/w/x', 'https://brunch.co.kr/@a/1', 'https://abc.tistory.com/3'] });
  assert.deepEqual(communitySourceNote(n, SOURCE_POLICY, 'restaurant').sites, ['나무위키', '브런치', '티스토리']);
});

test('withSourceNote: 근거 노드가 커뮤니티면 evidence.sourceNote, 아니면 결과 그대로', () => {
  const graph = { sources: { common: { id: 'maplestory' } }, nodes: [node(), { id: 'off', source: 'common', sources: [OFF] }] };
  const r = withSourceNote({ meaning: 'm', evidence: { nodeId: 'x', nodeLabel: 'X' } }, graph, SOURCE_POLICY);
  assert.equal(r.evidence.sourceNote.text, '커뮤니티에서 확인한 사실이에요 · 나무위키·인벤');
  assert.equal(r.evidence.nodeLabel, 'X');
  const plain = { meaning: 'm', evidence: { nodeId: 'off', nodeLabel: 'O' } };
  assert.equal(withSourceNote(plain, graph, SOURCE_POLICY), plain);
  const none = { meaning: 'm', evidence: null };
  assert.equal(withSourceNote(none, graph, SOURCE_POLICY), none);
});

test('sourceNoteText: 커뮤니티가 아니면 빈 문자열', () => {
  assert.equal(sourceNoteText(null), '');
  assert.equal(sourceNoteText({ kind: 'official' }), '');
});

test('실제 그래프: 커뮤니티 노드마다 출처 줄에 사이트 이름이 하나 이상 나온다', () => {
  for (const interest of ['maplestory', 'restaurant']) {
    const g = loadInterestGraph(interest);
    const community = g.nodes.filter(n => n.sourceKind === 'community');
    for (const n of community) {
      const note = communitySourceNote({ ...n, source: 'common' }, SOURCE_POLICY, interest);
      assert.ok(note.sites.length >= 1, `${interest} ${n.id}`);
    }
  }
});

/* ───── 수동 초안 도우미 ───── */

test('judgeUrl(T-256): 메이플 커뮤니티 두 번째 사이트 후보 중 robots·약관·차단으로 거절한 곳은 refused(확인 날짜와 함께)', () => {
  const j = u => judgeUrl(u, SOURCE_POLICY, 'maplestory');
  for (const u of [
    'https://gall.dcinside.com/board/view/?id=maplestory_new&no=1', // 약관 제16조: 사전 서면 동의 없는 크롤링 금지
    'https://www.fmkorea.com/1',                                    // robots User-agent * Disallow: /
    'https://arca.live/b/maplestory/1',                             // Cloudflare 확인 화면(403)
    'https://maplestory.fandom.com/wiki/MapleStory'                 // Cloudflare 확인 화면(403)
  ]) {
    const r = j(u);
    assert.equal(r.reason, 'refused', u);
    assert.match(r.detail, /2026-12-12 확인/, u);
  }
});

test('judgeUrl: 정책 통과·받지 않는 사이트(robots)·경로 밖·정책 밖·https 아님·주소 아님', () => {
  const j = u => judgeUrl(u, SOURCE_POLICY, 'maplestory');
  assert.deepEqual(j(NAMU), { ok: true, url: NAMU, kind: 'community', site: 'namuwiki', label: '나무위키' });
  assert.equal(j(OFF).kind, 'official');
  assert.equal(j('https://blog.naver.com/a/1').reason, 'refused');
  assert.equal(j('https://n.news.naver.com/article/1/2').reason, 'refused');
  assert.equal(judgeUrl('https://v.daum.net/v/1', SOURCE_POLICY, 'restaurant').reason, 'refused');
  assert.equal(j('https://namu.wiki/history/x').reason, 'pathNotAllowed');
  assert.equal(j('https://www.inven.co.kr/board/lineagem/1').reason, 'pathNotAllowed');
  assert.equal(j('https://example.com/a').reason, 'notInPolicy');
  assert.equal(j('http://namu.wiki/w/x').reason, 'notHttps');
  assert.equal(j('나무위키').reason, 'invalid');
  assert.equal(judgeUrl(NAMU, SOURCE_POLICY, 'nope').reason, 'notInPolicy');
});

test('buildCommunityDraft: 커뮤니티 하나면 두 번째 출처 필요, 틀은 파이프라인 수동 초안 꼴이고 본문은 없다', () => {
  const now = new Date(2026, 11, 9, 10).getTime();
  const { ok, draft } = buildCommunityDraft([NAMU, 'https://blog.naver.com/a/1'], { policy: SOURCE_POLICY, interest: 'maplestory', now });
  assert.equal(ok, true);
  assert.deepEqual(draft.pages, []);
  assert.equal(draft.candidates.length, 1);
  const c = draft.candidates[0];
  assert.deepEqual(c.sources, [NAMU], '거절된 주소는 빠진다');
  assert.deepEqual(c.facts, []);
  assert.match(c.id, /^TODO/);
  assert.equal(draft.draftNote.sourceKind, 'community');
  assert.equal(draft.draftNote.needsSecondSource, true);
  assert.deepEqual(draft.draftNote.sources, [{ url: NAMU, kind: 'community', site: 'namuwiki', label: '나무위키', retrievedAt: '2026-12-09' }]);
  assert.ok(draft.draftNote.reminders.some(r => r.includes('한 곳') || r.includes('1곳')));
  // 사실을 채우고 sourceKind를 붙이면 정책 검사에서 남는 것은 교차 확인뿐
  assert.deepEqual(checkNodeSources({ ...c, sourceKind: 'community' }, 'maplestory'), ['communityUncorroborated']);
});

test('buildCommunityDraft: 서로 다른 사이트 2곳·공식 + 커뮤니티는 교차 확인됨, 같은 사이트 둘은 아님, 공식만은 official', () => {
  const b = urls => buildCommunityDraft(urls, { policy: SOURCE_POLICY, interest: 'maplestory' }).draft.draftNote;
  assert.equal(b([NAMU, INVEN]).needsSecondSource, false);
  assert.equal(b([OFF, NAMU]).needsSecondSource, false);
  assert.equal(b([NAMU, NAMU2]).needsSecondSource, true);
  assert.equal(b([OFF]).sourceKind, 'official');
  assert.equal(b([OFF]).needsSecondSource, false);
  const r = buildCommunityDraft(['https://brunch.co.kr/@a/1'], { policy: SOURCE_POLICY, interest: 'restaurant' }).draft.draftNote;
  assert.ok(r.reminders.some(x => x.includes('가게')));
});

test('buildCommunityDraft: 받을 주소가 없으면 틀을 만들지 않는다', () => {
  const r = buildCommunityDraft(['https://blog.naver.com/a/1', 'https://example.com'], { policy: SOURCE_POLICY });
  assert.equal(r.ok, false);
  assert.equal(r.draft, null);
  assert.deepEqual(r.judged.map(j => j.reason), ['refused', 'notInPolicy']);
});

test('정책 파일: 받지 않는 사이트는 어느 관심사 정책에도 없다', () => {
  for (const r of SOURCE_POLICY.refused) {
    assert.ok(r.host && r.reason && /^\d{4}-\d{2}-\d{2}$/.test(r.checkedAt), r.host);
    for (const p of Object.values(SOURCE_POLICY.interests)) {
      for (const rule of [...p.official, ...p.community]) assert.notEqual(rule.host, r.host);
    }
  }
});
