#!/usr/bin/env node
// 커뮤니티 후보 수동 초안 도우미(T-214). 페이지는 가져오지 않는다(원문 저장 금지, D-5·ADR 0016).
// 사용: npm run draft:community -- <주소> [<주소2> ...] [--interest restaurant]
// 주소마다 출처 정책 판정을 stderr에, 사실 후보 틀(JSON)을 stdout에 낸다. 틀은 노드 파이프라인 수동 초안 파일
// (.tmp/node-pipeline/<관심사>-batch-N.draft.json) 꼴이라, facts·tags를 채워 저장한 뒤 check를 돌린다.
import { SOURCE_POLICY } from './source-policy.mjs';
import { buildCommunityDraft } from './draft-community-lib.mjs';

const args = process.argv.slice(2);
const i = args.indexOf('--interest');
const interest = i >= 0 ? args[i + 1] : 'maplestory';
const urls = args.filter((a, k) => !a.startsWith('--') && !(i >= 0 && k === i + 1));
if (!urls.length) {
  console.error('사용: npm run draft:community -- <주소> [<주소2> ...] [--interest maplestory|restaurant]');
  process.exit(2);
}

const { ok, judged, draft } = buildCommunityDraft(urls, { policy: SOURCE_POLICY, interest });
for (const j of judged) {
  console.error(j.ok ? `통과  ${j.kind}${j.label ? `(${j.label})` : ''}  ${j.url}` : `거절  ${j.reason}  ${j.url}\n      ${j.detail}`);
}
if (!ok) {
  console.error('받을 수 있는 주소가 없어 틀을 만들지 않았어요.');
  process.exit(1);
}
if (draft.draftNote.needsSecondSource) console.error('교차 확인이 아직 안 돼요: 공식 출처 1곳이나 다른 커뮤니티 사이트 1곳이 더 필요해요.');
console.log(JSON.stringify(draft, null, 2));
