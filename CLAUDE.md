# 좋은비유네용 (good-metaphor)

웹페이지의 모르는 문장에 커서를 올리면, 사용자의 관심사(기본: 메이플스토리)에 빗대 한 줄로 풀어 주는 크롬 확장(MV3). 관심사를 "개념 노드 + 추상 태그" 그래프로 저장하고, 문장과 구조가 같은 노드를 찾아(그래프 RAG) 그 사실만 근거로 LLM이 비유를 만든다.

- 기획서(살아 있는 문서): https://claude.ai/code/artifact/3706cfb6-01aa-4284-8f81-8393cdad7313
- 할 일 목록: `docs/TASKS.md` ← **작업은 항상 여기서 시작**
- 설계 결정 기록: `docs/decisions/`
- 검색 품질 기록: `docs/EVAL_LOG.md`
- 앱 이름 "좋은비유네용"(2026-10-11 확정, 변경은 T-115)의 밈 배경, 메이플 커뮤니티 용어 분류, 식당 모드 방안: `docs/naming-meme.md`
- 작동 방식·인프라 소개 페이지: `docs/intro.html` (구조가 바뀌면 이 페이지의 구성도도 함께 고친다)
- 다음 아키텍처(LightRAG 서버 + 맥 추출 노드): `docs/architecture-lightrag.md`(원본, Mermaid 그림), `docs/architecture-lightrag.html`(시각화 버전), ADR 0006, 최신화(패치·밈)는 ADR 0007. 설계를 바꾸면 세 곳을 함께 고친다

## 현재 상태 (2026-10-17)

PoC 완료, 실제 키·실제 모델로 확인됨.
- **검색:** 임베딩 `multilingual-e5-base`(2026-11-01, ADR 0009). 평가셋 40문장(T-103) 혼합 hit@1 27/35(77%), hit@3 94%, 금융 10/12(실제 확장 기준, ADR 0011). 은어 문장 4개 추가(T-114, 별칭 부스트 0.08) 뒤 31/39, 태그 예문 보강·화폐 가치 하락 감점 0.03(T-135) 뒤 35/39, 애매한 별칭(세금·펑)은 메이플 단서가 있을 때만(T-149) 뒤 34/39, `loss_risk` 예문 보강·단서 조사 규칙(T-152) 뒤 **40/44(91%, 은어 홀드아웃 5문장 추가), 은어 9/9, 검증 13/14, 음성 6/6**, 회귀 없음. 단 일부 문장은 1위와 2위 차이가 0.001~0.002라 예문 한 줄에도 흔들린다(T-150). 태그에 다른 분야 예문, 노드 텍스트는 구조 먼저, 경제 태그 감점. 회귀 가드 39문장(`npm run eval -- --guard`). 첫 로드 39초(266MB 다운로드), 이후 3초, 호버 임베딩 약 0.12초.
- **LLM:** 무료 Gemini(`gemini-3.8-flash`)·Groq(`openai/gpt-oss-120b`) 키로 스모크 통과(T-101·T-119). 실제 확장 호버는 3.6~9.1초로 느리다(T-117 뜻 먼저, P0). Groq가 5~10배 빠르지만 존댓말·추상화 품질을 다듬어야 한다(T-122). 503·429는 재시도한다(T-121). 기본은 Groq `gpt-oss-120b` → Gemini `gemini-3.5-flash-lite` → NVIDIA `nemotron-3.5-super-vl` fallback 체인 → 맨 뒤 로컬 Ollama `gemma4:12b`(최종 방어선)(순위는 더 붙을 수 있음, `admin.json` `fallbackChain`에 추가만), 429 모델은 쿨다운(T-124, ADR 0008).
- **데이터:** 공통 그래프 사실은 2026-10 패치 노트로 검수(2026.10.11-1).
- **결정됨:** 앱 이름 "좋은비유네용"(변경은 T-115), 기본 트리거 Alt + 첫 실행 선택(D-1), 두 번째 관심사 식당·로그인 없이(D-4), 문서 출처(D-5), 커뮤니티 출처(D-8, ADR 0016), 검수 방식(D-3), 최신화 설계(ADR 0007). D-2(로그인)는 L3 전에 정한다.
- **결정됨(D-6, 2026-11-28):** 제품 안 에이전트(ADR 0017), 호버 다음 사용자가 부를 때만. 첫 구현 T-216 이어 묻기, "이 글 풀어 주기"는 페이지 글 전송 범위 결정까지 보류.
- **다음 큰 기능:** 말풍선 원클릭 피드백 루프(ADR 0010, 제안). 👎 한 번이면 그 자리에서 다시 비유하고, 교정은 승인 뒤 태그 예문으로 그래프에 들어간다. 순서 T-129 → T-106 → T-130·T-131·T-132, 서버 전송 동의는 첫 실행 화면(T-116, D-7 결정).
- 테스트는 가짜 LLM 서버와 대체 임베더로 돈다. Node 22 이상.

방향: 검색을 EC2의 LightRAG 서버로 옮기고, 엔티티·관계 추출만 사용자의 M2 Pro 맥(16GB, Ollama)에 Tailscale로 맡긴다(ADR 0006, 제안 상태). 지금 확장의 브라우저 파이프라인은 서버 장애 시 대체 경로로 남는다. 다음 작업 순서는 T-113 → T-117 → T-122 → T-115, 서버 트랙은 L0(T-401~T-405, AWS·도메인 준비 필요). 서버 코드는 `server/`(Python, FastAPI)에 있다. 확장이 서버를 쓰는 데 꼭 필요한 것은 확장의 서버 출처 권한이다(설정 화면 `서버 주소 허용`, 없으면 `no-permission`으로 로컬). 권한이 있으면 서비스 워커 fetch는 CORS에 묶이지 않는다. 서버 CORS(`ALLOWED_ORIGINS`, 기본 닫힘)는 권장하는 덧댐일 뿐 접근 제어가 아니고, 실제 관문은 설치 토큰 + 요청 한도다(T-141, `server/README.md`). T-402 뼈대로 `/health`와 `/v1/analogy`가 있고, 테스트는 `cd server && .venv/bin/pytest -q`(CI는 `ci.yml`의 `server` 잡에서 같은 테스트를 돌린다), 로컬 실행은 `server/`에서 `docker compose up`. 인프라 절차는 `infra/`에 둔다(아직 없음).

## 여러 세션이 동시에 작업할 때

- 작업 하나 = 세션 하나 = 브랜치 하나. 같은 파일을 크게 고치는 작업은 동시에 잡지 않는다(예: T-113·T-120은 `retrieval.js`, T-117·T-122는 `providers.js`·`prompt.js`·`pipeline.js`, T-114·T-304는 `graph.js`·공통 그래프 JSON).
- `docs/TASKS.md`는 모든 PR이 고친다. 표의 자기 작업 줄과 작업 로그 맨 위 한 줄만 고치고, 충돌이 나면 양쪽 줄을 모두 살린다.
- 시작 전에 `gh pr list --state open`으로 다른 세션이 이미 잡은 작업(`진행`·`리뷰`)을 확인한다.

## 명령

```bash
npm install                      # 처음 한 번 (esbuild, transformers.js, playwright)
npx playwright install chromium  # e2e용 브라우저, 처음 한 번
npm run build                    # src/offscreen-src.js → extension/offscreen.js + wasm 복사
npm test                         # 단위(node:test) + e2e(Playwright). 커밋 전 항상 통과시킬 것
npm run test:unit                # 순수 함수만, 1초 이내
npm run test:e2e                 # 확장을 실제 크롬에 로드. CHROMIUM_PATH=... 로 브라우저 지정 가능, HEADED=1 로 화면 보기
npm run eval                     # 실제 확장(크롬) 안에서 임베딩해 검색 품질(hit@1/@3). -- -v 틀린 문장, -- --node 빠르지만 실제와 다를 수 있음
npm run check:embed              # 실제 모델 로드 시간·호버 시간, 시험해 보기 1위가 평가와 같은지(59문장)
npm run eval:fallback            # 모델 없이 같은 평가
npm run eval:fallback -- --baseline  # 대체 임베더 기준선(tools/eval-fallback-baseline.json, 5개 셋 문장별 1위)과 비교: 새로 틀림·맞음·1위 바뀜·상위 3. 맞던 문장이 1위에서 틀리면 실패(CI `test` 잡). 받아들이면 `--write-baseline`으로 다시 써 같은 PR에 커밋 (T-179)
npm run eval -- --guard           # 회귀 검사: tools/eval-guard.json 문장이 하나라도 틀리면 실패. 검색을 바꾸는 PR은 항상 돌린다
npm run eval -- --holdout         # 평가셋 대신 홀드아웃(tools/eval-unseen.json, 예문 고를 때 보지 않는 문장)만 채점. 출력 끝에 여유(1·2위 점수 차) < --margin(기본 0.005) 문장 목록, -v면 문장별 여유. --margin-guard면 가드 문장의 작은 여유도 실패(T-150). 이미 얇은 가드 문장은 `tools/eval-margin-known.json` 바닥 기준선이라 새로 얇아지거나 바닥보다 얇아질 때만 실패, 받아들이면 `--write-margin-known`(T-188)
npm run eval -- --rewrite gemini  # 질의를 LLM으로 추상화해 함께 비교(키 필요, 결과는 .tmp에 캐시)
npm run eval -- --interest restaurant  # 식당 관심사 평가셋(tools/eval-set-restaurant.json)을 식당 그래프로 채점(T-302). --guard는 tools/eval-guard-restaurant.json, --holdout은 tools/eval-unseen-restaurant.json(T-156). --server·--margin-guard는 메이플만
npm run eval -- --server <url>    # 같은 문장을 analogy-api 서버 후보 순위로도 채점 + 관문 한 줄(T-405). --server-only, --rpm 20, --token
npm run eval -- --judge gemini-choice  # 판정기에 문장 → 추상 태그를 물어 태그 top-1·대신/함께 hit@1·회귀·지연(T-120, ADR 0014). 결과는 .tmp 캐시, --rpm 10, --judge-weight 0.05. 호버에는 안 씀
npm run smoke:providers          # 실제 키로 제공자 호출 확인(키 있는 제공자만). CI에서는 Actions 탭 → smoke → Run workflow
npm run eval:ci -- <프리셋>       # 실제 크롬 평가 묶음(guard·full·precomputed·precise-judge-offline·custom, tools/eval-ci-lib.mjs). 로그 .tmp/eval-ci, 하나라도 실패면 실패. 맥 없이는 Actions 탭 → eval → Run workflow(같은 프리셋, 키 없음, 모델 캐시, 요약·로그·벡터는 아티팩트, CI는 커밋 안 함) 또는 `eval/` 브랜치 push(guard) (T-200)
npm run build:vectors            # 공통 그래프 노드·태그 벡터를 실제 확장(크롬, q8, 한 문장씩)으로 미리 계산해 extension/data/vectors/<관심사>.json에 쓴다. 그래프·태그 예문·admin.retrieval 텍스트 방식을 바꾼 PR은 다시 돌려 같은 PR에 커밋(T-193, ADR 0015). -- --verify 다시 임베딩해 비트 동일 확인, -- --interest <id> 한 관심사
npm run check:vectors            # 크롬 없이(CI): 벡터 파일 형식·embedderId·접두어가 admin.json과 맞는지(틀리면 실패), 그래프와 어긋난 항목은 경고만(-- --strict면 실패)
npm run eval -- --precomputed     # 그래프 벡터를 동봉 파일에서 꺼내 채점, 런타임과 비트 동일 수 출력(T-193)
npm run eval -- --set tools/eval-expand-maplestory.json  # 그 파일 문장만 채점(가드 대상 아님). 확장 노드마다 다른 분야 문장 하나, 노드가 실제로 쓰이는지 보는 셋(T-191)
node tools/scale-bench.mjs        # 합성 1,000노드 그래프(.tmp/scale에만)로 첫 로드·호버·vecCache·여유를 실제 크롬에서 측정(T-193, 30분 안팎)
npm run check:corrections -- <내보낸.json>  # 운영자용 교정 내보내기를 평가셋·검증셋·가드와 대조(베낀 예문 후보를 거름). 반영 절차는 /approve-corrections
npm run draft:community -- <주소> [<주소2>]  # 커뮤니티 사실 후보 틀(출처 정책 판정, 받지 않는 사이트 거절, 페이지는 안 가져옴). --interest restaurant (T-214, ADR 0016)
npm run node-pipeline:index|draft|check|gate|apply|accept-alt -- --interest <id>  # 반자동 노드 파이프라인(T-194·T-195): 공식 페이지 색인 → 절 단위 LLM 후보(캐시·--max-calls) → 자동 검사 시트 → 회귀 관문(대체 → 실제 확장, 대안 정답 후보 표) → 패치. 원문 저장 안 함, 실제 그래프는 --write-real + 관문 browser만. tools/node-pipeline/README.md
```

확장 수동 실행: `chrome://extensions` → 개발자 모드 → 압축해제된 확장 로드 → `extension/`. 코드를 고치면 확장 카드의 새로고침 버튼 + 페이지 새로고침.

## 구조

```
extension/                   크롬에 로드되는 폴더. 빌드 결과(offscreen.js, vendor/)도 커밋한다
  background.js              서비스 워커. explain() 파이프라인과 모든 메시지 핸들러
  content.js / content.css   커서 아래 문장 찾기(Intl.Segmenter), CSS Highlight, Shadow DOM 말풍선. 모든 프레임에 들어가고(서브프레임은 최상위 호스트도 제외 검사, 모르면 꺼짐), 열린 Shadow DOM 문장도 찾는다 (T-111). 드래그로 고른 범위가 있고 커서가 그 위면 문장 대신 고른 글 전체(400자 상한, 넘치면 문장 경계에서 자르고 말풍선에 한 줄, 같은 거름: 입력칸·코드·비밀번호 폼 글자 빼기, T-182)
  offscreen.html / .js       임베딩 모델 실행 (빌드 산출물, 직접 고치지 말 것 → src/offscreen-src.js)
  options.* / popup.*        설정·팝업 UI
  lib/config.js              설정 우선순위: admin.json < chrome.storage.managed < 사용자 설정(잠금 아닐 때)
  lib/providers.js           LLM 제공자 레지스트리 + 호출 (gemini, openai-compat, anthropic, demo)
  lib/fallback.js            순위 fallback 체인(길이 제한 없음, 순위는 더 붙을 수 있음) + 429 쿨다운 (ADR 0008)
  lib/stores.js              공통 저장소 로더 `loadCommonGraph(interestId)`(관심사별 캐시, 기본·모르는 id는 메이플, 원격 주소는 메이플만, T-302) + 사용자 저장소 어댑터(none / local-dev / remote)
  lib/graph.js               그래프 병합(공통 + 오버레이), 검증, 임베딩 텍스트
  lib/retrieval.js           점수 = 직접 유사도 × w1 + 최고 태그 유사도 × w2 + boost. 감점은 `retrievalFor(admin.retrieval, graph)`: 관심사 그래프 `tagPenalty`(선택)가 admin 값을 태그별로 덮어씀(T-156, 메이플 그래프엔 없음)
  lib/pipeline.js            비유 생성 핵심(추상화·프롬프트·호출·규칙 1·근거 검사), 확장과 eval:gen이 같이 씀 (T-104)
  lib/grounding.js           근거 검사: usedFact가 고른 노드 facts와 맞는지 + 비유 숫자가 facts·라벨·원문에 있는지 (T-123)
  lib/judges.js              판정기 레지스트리(gemini-choice, jev 자리): 선택지·확률로만 답함. 평가 도구 전용, 호버 경로 미연결 (T-120, ADR 0014)
  lib/feedback.js            말풍선 피드백 층: 문장별 👎 제외·고른 개념 고정, 500건, 캐시 지문 (ADR 0010). `feedbackForGraph`로 지금 그래프에 없는 노드(다른 관심사) 기록은 빼고 쓴다 (T-302)
  lib/verify-history.js      교정 진단 회귀 확인(`tryFix`·`verifyHistory`): 고정·내 태그 예문을 사본에 적용하고 과거 피드백 문장 벡터로 전·후 1위 비교, 말풍선 경고 한 줄 (T-221)
  lib/corrections.js         교정 → 예문 후보(가림·금칙어·중복·길이), 내 태그 examples 반영(로그인만, 태그당 5개), 운영자 내보내기 JSON (T-131)
  lib/embed-each.js          임베딩은 항상 한 문장씩 (q8 묶음 차이, ADR 0011)
  lib/site-filter.js         제외 사이트 판정·`frameHosts`(최상위 호스트)·background 이중 방어. 클래식 스크립트(`globalThis.AnalogySiteFilter`) — 콘텐츠·background·팝업·설정이 같이 씀 (T-107·T-111)
  lib/place.js               말풍선 배치: 호버한 줄(인덱스) 아래, 넘치면 위. 고른 범위는 마지막 줄 아래, 넘치면 첫 줄 위(`placeBoxSpan`) (클래식 스크립트, T-109·T-182)
  lib/selection.js           고른 범위 순수 함수: 공백 접기·2자 미만 거름·400자 문장 경계 자르기·커서가 범위 위인지 (클래식 스크립트, T-182)
  lib/shadow.js              열린 shadow root 모으기·shadow 경계 블록·`composedParent` (클래식 스크립트, T-111)
  lib/vec-cache.js           그래프 벡터 캐시 정리: 다른 임베더 삭제, 2,000개 LRU (T-110). 미리 계산 벡터로 덮인 텍스트는 넣지 않는다(T-193)
  lib/precomputed-vectors.js 미리 계산 벡터 파일(f32le-base64, 런타임과 비트 동일) 형식·조회: embedderId·passagePrefix·sha1(텍스트)가 맞을 때만 쓰고 아니면 런타임 임베딩 (T-193, ADR 0015)
  lib/blocklist.js           금칙어 필터(`applyBlocklist`): 출력 직전·스트리밍 뜻·서버 결과·정밀 모드 추상화까지. 확장·서버 같은 규칙 (T-114)
  lib/grounding-log.js       근거 검사로 숨긴 비유를 이 기기에 기록(가린 문장, 금칙어 제외, 300건)·7일 집계·오탐 표시, 보내기 동의 시 운영자 내보내기에 샘플 (T-146)
  lib/prompt.js              프롬프트, 데모 응답, 조사 처리
  lib/agent.js               제품 안 에이전트 루프(T-216, ADR 0017): JSON 액션 ReAct(`{action,args}`/`{final}`), 단계·호출 상한(4·4), 같은 도구·인자 반복 멈춤, 형식 틀리면 한 번 다시, `debug.trace`, 하루 호출 상한 `takeDailyCall`, 선택 검증기 훅 `verify`(지면 실패 이유를 관찰로 붙여 다시, `maxVerifies`면 `stop: 'verify'`, T-220). chrome.* 없음, ask·도구·budget 주입. 제공자 고유 function calling 안 씀(규칙 7)
  lib/agent-tools.js         에이전트 1 "말풍선 이어 묻기": 읽기 전용 도구(get_node_facts·search_graph·search_by_tag), 프롬프트(호버와 같은 범위만, 문단 전송 보류), 최종 답 검사 `finalizeAnswer`(규칙 1: 호버 후보 ∪ 도구로 본 노드만 → 근거 검사 → 금칙어), `runFollowup`. background `agent:ask`가 부르고, 하루 상한은 admin `agent.dailyCallCap`(호버 한도와 따로, `chrome.storage.local` `agentCalls`)
  lib/agent-diagnose.js      에이전트 3 "👎 교정 진단"(T-220): 원인 7개(structure·tag·facts·tone·number·meaning·none, 말풍선엔 고정 문구), 원래 결과 기록에서 코드 단서(`diagnoseHints`), 검증기 `verifyDiagnosis`(👎 개념 금지 → 규칙 1 → 근거 검사 → 금칙어 → 해요체), `runDiagnose`(5단계·LLM 4회·검증 2회, 이어 묻기 도구·하루 상한 공유), 쓰기 제안 `diagnoseAction`(고정, 로그인 + 내 노드·내 태그면 가린 예문 미리보기). 이 모듈은 쓰지 않는다
  lib/interest-helper.js     에이전트 2 "새 관심사 만들기 도우미"(T-225): 코드가 순서를 쥐는 Plan-and-Execute + 평가자-개선자 상태 머신 `helperStep`(한 단계 = LLM 많아야 1회). 계획(못 덮은 통제 어휘 태그를 채울 익숙한 개념, 없는 구조는 skip) → 초안(`parseDraft` 거름, 출처 URL은 있으면 `sources`) → 평가(코드: 금칙어·수치·근접 중복 / LLM: 태그 적합성·익숙함·이름) → 고쳐 쓰기(노드당 1회, drop 가능) → 빈 태그 남으면 다시 계획(3바퀴) → 쓰기. 상한 초안 20·LLM 12·단계 30, 같은 태그 2번 실패면 "이 관심사에 없음". 상태는 JSON 하나, 쓰기는 `deps.write`로 검수 대기 노드만(`helperDraftNodes`·`mergeHelperDrafts`). chrome.* 없음
  lib/node-checks.js         노드 검사 순수 함수(수치 `changingNumbers`·구조 먼저·대체 임베더 근접 중복 `dupIndex`·태그 적합성 프롬프트/답 읽기). `tools/node-pipeline/check.mjs`·`tag-fit.mjs`는 다시 내보내기만, 도우미와 같은 기준(T-225)
  lib/fallback-embed.js      모델 없을 때 쓰는 글자 n-gram 임베더
  config/admin.json          배포자 설정 (기본 제공자·모델, 허용 목록, 잠금, 저장소 주소, 가중치)
  data/common/tags.json     추상 태그 29개(통제 어휘, 규칙 9)의 원본. 새 태그는 맨 뒤에만(T-171: fixed_cost_leverage·vendor_lock_in, T-176: brokerage_fee, T-206: compliance_procedure, T-219: queue_rationing·self_service·time_window(T-223에서 lunch_peak·business_hours_limit이 씀, self_service는 쓰는 노드 없음), T-223: limited_attempts·risk_reward_tradeoff(T-227에서 ghost_park_charm이 risk_reward_tradeoff를 씀), T-256: cooling_off(character_delete_wait가 씀), T-263: seasonal_window(식당 summer_menu가 씀)). 관심사 그래프는 태그 id만 참조하고, 로더가 합친다 (T-304, ADR 0012)
  data/common/maplestory.json 공통 저장소 그래프 (노드 81, 엣지 78, 태그는 id만, T-172·T-191). 노드 `aliases`(게임 은어)는 임베딩하지 않고 문장에 그대로 있을 때 `retrieval.aliasBoost`만 더함 (T-114). 약한 별칭(`weakAliases`)은 그래프 `cueWords`(메이플 단서 명시 목록, `cueWordProblems`로 일반어·다른 관심사 낱말 검사)가 문장에 있을 때만 (T-199)
  data/common/restaurant.json 두 번째 공통 관심사 "식당" 그래프 (노드 66, 엣지 53, T-196·T-207·T-192에서 넓힘, 공통 태그 id만(T-168·T-171), 수치 없음, 중립 테마, `noMatchText`). 팝업·설정 "관심사"(설정 `interest`)로 로그인 없이 고른다. 서버는 메이플만 알아 식당이면 로컬 (T-302)
  data/vectors/<관심사>.json  미리 계산한 공통 그래프 벡터(데이터, 규칙 4). `npm run build:vectors`가 만든다. 직접 고치지 말 것 (T-193)
  data/common/blocklist.json  금칙어 용어 카드(ADR 0007 형식, `승인`만 필터에 씀). 확장·서버가 같이 읽음 (T-114)
  data/common/source-policy.json 출처 정책 원본(관심사별 공식·커뮤니티 호스트, 사이트 이름 `label`, ADR 0016). 말풍선 "커뮤니티에서 확인한 사실" 줄(`lib/source-policy.js`)·tools·서버 테스트가 같이 읽음 (T-214)
src/offscreen-src.js         오프스크린 원본 (transformers.js 번들 입력)
tools/eval.mjs, eval-set.json 검색 품질 평가
tools/source-policy.mjs      공통 그래프 출처 정책 판정(교차 확인·노드 검사, ADR 0016). 정책 원본은 `extension/data/common/source-policy.json`(T-214에서 옮김), 확장·서버 그래프 테스트와 노드 파이프라인이 같이 씀
tools/eval-set-restaurant.json 식당 관심사 평가셋(`npm run eval -- --interest restaurant`, T-302). 식당 홀드아웃 `eval-unseen-restaurant.json`(조정에 안 씀)·식당 가드 `eval-guard-restaurant.json`(T-156)
tools/eval-gen.mjs           생성 품질 평가(`npm run eval:gen -- --judge`, 다른 모델이 근거·구조·자연스러움 채점)
tests/unit/                  node:test 단위 테스트 (lib/* 순수 함수)
tests/e2e/                   Playwright: 가짜 LLM(:8765) + 테스트 페이지(:8766) + 확장 사본(.tmp/ext-e2e)
scripts/                     build, prepare-e2e
```

호버 한 번의 흐름: content.js가 문장(커서가 고른 범위 위면 고른 글, 단어는 빈 값, T-182)·단어·앞 문장을 포트(`explain`)로 보냄 → background가 그래프 병합 → 미리 계산 벡터(동봉 파일, T-193)·벡터 캐시 확인(없으면 offscreen에서 임베딩) → 문장 임베딩 → `retrieve()` 상위 후보 → 그 문장 피드백 적용(👎 제외·고정) → 3개 → LLM 1회(정밀 모드는 2회) → nodeId 검증 → 근거 검사(usedFact·숫자) → 결과 캐시(session) → 단계별 `stage` 메시지, 스트리밍 중 뜻이 완성되면 `partial`(meaning만), 마지막에 `result`를 포트로 돌려줌.

이어 묻기(T-216): 결과 말풍선의 `이어 묻기` → 칩(왜 비슷해요?·다른 비유는요?)·입력칸 → content.js가 `agent:ask`(같은 payload + 방금 결과 + 후보 id) → background `followup()`이 같은 fallback 체인으로 `runFollowup`(LLM 최대 4회, 호출마다 하루 상한 차감) → 최종 답 검사 → 말풍선 아래 Q/A(최근 3개). 호버 결과 캐시·피드백 기록은 건드리지 않는다.

교정 진단(T-220): 👎 → 지금처럼 빠른 다시 비유(기본 경로 그대로) → 말풍선에 `왜 틀렸는지 살펴볼게요`(opt-in) → content.js가 `agent:diagnose`(같은 payload + 👎한 결과 기록(후보·점수·근거 검사·끝맺음·이유 칩) + 다시 만든 비유 + 👎 개념 id) → background `diagnose()`가 같은 fallback 체인으로 `runDiagnose`(읽기 도구 → final → 검증기, 지면 이유를 넣어 다시) → 한 줄 진단 + 새 비유, 아니면 "여기까지 했어요" + 이유. 쓰기는 버튼을 눌러야만 `agent:diagnose-apply`: 피드백 층 pick(고정), 로그인 + 내 노드·내 태그면 같은 pick을 `syncCorrections`가 내 태그 예문으로(서버 측에서 제안을 다시 계산, 로그아웃이면 예문 거절). 공통 그래프는 쓰지 않는다.

새 관심사 도우미(T-225): 설정 "AI로 초안 만들기"(로그인만) `도우미로 만들기`(이름 + 메모 선택 + 시작 방식) → background `helper:start`가 `chrome.storage.session` `interestHelper`에 상태를 만들고 `runHelper`를 돌림(단계마다 저장, 서비스 워커가 깨면 맨 끝 `readHelper`·`helper:status`가 이어 감, LLM은 `agentDeps` 체인 `agent.providerOrder`, 호출마다 `agentCalls` 하루 상한 차감) → 설정 화면은 `helper:status`를 0.8초마다 물어 단계 줄·뺀 이유·없는 태그를 보임 → 끝나면 background가 로그인한 같은 사용자 오버레이 뒤에 검수 대기 노드만 붙여 저장, 화면은 다시 읽음(저장 안 한 편집이 있으면 새 노드만 붙임). 데모 제공자면 안내만, `한 번에 만들기`(T-301 `graph:draft`)는 그대로.

## 지켜야 할 규칙

1. **근거 밖 비유 금지.** LLM이 고른 `nodeId`가 후보에 없으면 비유를 숨기는 검증(`lib/pipeline.js` `runAnalogy`, background.js가 부름 — 근거 검사 `lib/grounding.js`도 같은 곳)을 절대 빼지 않는다. 프롬프트의 "근거에 없는 사실을 지어내지 않는다" 규칙도 유지.
2. **공통 그래프 facts에는 자주 바뀌는 수치를 넣지 않는다**(확률표, 최대 강화 단계, 가격). 게임 패치로 틀려진다. 예외는 날짜와 함께 판본별로 통째 교체되는 공식 패치 노트 원문뿐이다(ADR 0007). 노드 추가는 `/add-common-node` 절차를 따른다.
   **출처(D-5·D-8, ADR 0016):** 공식·공공 출처가 먼저이고, 정책(`extension/data/common/source-policy.json`)에 있는 커뮤니티(메이플 나무위키·인벤, 식당 나무위키·티스토리·브런치)에서 확인한 사실도 쓴다. 사실만 우리 문장으로, 원문은 저장·인덱싱하지 않고 URL만, 커뮤니티 출처가 있으면 `sourceKind: "community"` + 교차 확인(공식 1개 또는 서로 다른 사이트 2곳), 공식과 어긋나면 공식 우선, 커뮤니티는 긁지 않는다(한 쪽씩, robots 준수). 식당은 특정 가게 이름 금지. 판정은 `checkNodeSources`(그래프 테스트·파이프라인 apply).
3. **저장소 두 층을 섞지 않는다.** 로그아웃 = 공통만, 로그인 = 공통 + 오버레이. 공통 그래프 파일을 사용자 데이터로 고치지 않는다. 사용자 노드 id는 `u:` 접두어. **예외: 말풍선 피드백 층**(D-7, ADR 0010)은 로그아웃이어도 사용자 크롬 프로필(`chrome.storage.local` `feedback`)에 저장해 그 사용자 결과에만 반영한다. 피드백은 후보 제외·고정만 하고 그래프 파일·새 사실·새 태그를 만들지 않는다.
4. **원격 코드 금지(MV3·웹스토어 정책).** 스크립트와 wasm은 모두 확장 안에 번들한다. 모델 가중치(데이터)만 원격에서 받는다. CSP는 `script-src 'self' 'wasm-unsafe-eval'`.
5. **UI 문구는 한국어 존댓말(~요), 짧고 구체적으로.** 코드 주석도 한국어.
6. **테마는 관심사에 붙는다.** 메이플 = 인게임 툴팁풍(어두운 남색 + 잠재능력 등급색을 의미별로), 그 외 = 중립 테마. 설정 화면은 중립 + 주황 포인트. 가이드 사이트 UI를 따라 하지 않는다.
7. 새 제공자는 `PROVIDERS`에 항목 추가로 끝나야 한다. 호출 로직을 제공자별로 흩뜨리지 않는다.
   LLM 호출 순서는 `config/admin.json`의 `fallbackChain`(ADR 0008)이고 **순위는 앞으로 계속 더 붙는다**(사용자 안내, 2026-10-18). 코드·테스트·문서·UI 문구에 체인 길이나 "1·2순위"를 가정하지 않는다. 순위 추가는 배열에 항목만 넣고 코드는 고치지 않는다(절차는 ADR 0008 "순위를 더할 때").
8. **호버는 맥에 기대지 않는다.** 맥(로컬 Ollama)의 주 용도는 인덱싱 추출이고 꺼져 있을 수 있다. 호버 LLM은 클라우드 무료 모델 체인이 먼저이고, 로컬 Ollama는 **체인 맨 뒤 최종 방어선**으로만 쓴다(`def.local`, 어떤 설정이든 다른 무료 모델이 무조건 앞, 사용자 결정 2026-10-18, T-127). 꺼져 있으면 건너뛰는 것과 같다.
9. **추상 태그는 통제 어휘다.** 원본은 `data/common/tags.json`(ADR 0012). 공통 그래프와 태그 파일을 합치는 곳은 런타임마다 로더 한 곳(확장 `stores.js` `loadCommonGraph`, Node `tools/load-graph.mjs`, 서버 `config.load_common_graph`)이고, `maplestory.json`을 직접 읽지 않는다. 추출 프롬프트와 질의 키워드 프롬프트가 같은 목록에서 생성돼야 하고, 목록 밖 추상구조는 버린다.
10. **맥은 인터넷에 포트를 열지 않는다.** Ollama는 127.0.0.1에만, 노출은 `tailscale serve`로 테일넷에만.
11. **커뮤니티 멸칭·실존 인물을 출력하지 않는다.** 쌀숭이·리선족 같은 멸칭과 신창섭(김창섭 디렉터) 같은 실존 인물은 그래프·프롬프트·UI 어디에도 넣지 않는다. 밈은 앱 말투에만 아껴 쓴다(`docs/naming-meme.md`). 금칙어 목록은 `data/common/blocklist.json` 한 곳에만 두고(테스트 제외), 확장·서버가 출력 직전에 이 파일로 거른다(T-114). 프롬프트에는 금칙어를 넣지 않고 "멸칭·실존 인물 금지" 규칙 한 줄만.

## 함정 (한 번씩 밟은 것)

- 서비스 워커에서는 동적 `import()`가 막혀 있다. 그래서 임베딩은 오프스크린 문서에서 돈다. background.js에 `await import(...)`를 쓰지 말 것.
- transformers.js의 `env.useWasmCache`는 꺼 둬야 한다(blob: URL import가 확장 CSP에 막힘). wasm 경로는 `chrome.runtime.getURL('vendor/...')`.
- 확장 페이지는 `eval`이 막혀 있어 Playwright `waitForFunction('문자열')`이 실패한다. `page.evaluate(함수)`나 `expect.poll`을 쓴다.
- 모델 다운로드처럼 긴 작업 중 서비스 워커가 잠들 수 있다. `keepAlive()`로 감싼다.
- **검색 조정은 회귀 0이어야 한다**(사용자 원칙, 2026-10-18). 합계가 올라도 잘 맞던 문장이 틀리면 채택하지 않는다. q8 임베딩은 함께 묶인 배치에 따라, 그리고 Node와 브라우저 사이에서 벡터가 달라진다. 임베딩은 항상 `embedEach`로 한 문장씩, 평가는 실제 확장 안에서 한다(ADR 0011). Node 수치를 실제 결과처럼 보고하지 말 것.
- 회사망 등에서 Hugging Face가 막히면 모델 로드가 실패하고 대체 임베더로 바뀐다(`fallbackOnError`, T-102 전에는 오프스크린 상태의 `error` 필드 때문에 실제로는 대체로 안 바뀌고 "Failed to fetch"로 실패했다). 설정 화면 검색 모델 칸에 "대체 검색 사용 중 · 모델 로드 실패: <한국어 원인>"이 보인다. 오프스크린 응답에 `error` 키를 상태 값으로 넣지 말 것(`offscreen()`이 요청 실패로 보고 던진다, 로드 실패 원문은 `loadError`). 품질 비교 때 `debug.embedderId`를 꼭 확인.
- `admin.json` `embedding.remoteHost`로 모델 파일을 사내 미러에서 받을 수 있다(https만, localhost는 http 허용, e2e 느린 네트워크 테스트가 씀). 개인정보 처리방침은 모델 출처를 Hugging Face로만 적어서 **스토어 빌드는 기본값이 아니면 멈춘다**(`serverUrlErrors`). 서비스 워커 수명 확인은 Playwright가 서비스 워커에 붙으면 유휴 종료가 꺼지므로 `tests/e2e/raw-cdp.mjs`로 한다.
- 모델 ID·가격은 2026-09-28에 각 사 문서로 확인한 값이다. 바뀌면 `config/admin.json`의 `defaultModels`·`fallbackChain`과 `lib/providers.js`를 함께 고친다.
- **모델을 고르거나 바꿀 때 성능 비교는 [Artificial Analysis 리더보드](https://artificialanalysis.ai/leaderboards/models)를 먼저 참고한다**(지능 지수, 출력 속도, 첫 토큰 지연, 가격). 후보를 거기서 추린 뒤 `npm run smoke:providers`(`--all-models`)로 이 앱 기준(뜻까지 시간, 존댓말, 근거 준수, JSON, 무료 한도)을 직접 잰다. 리더보드 수치는 확인한 날짜와 함께 적는다.
- Gemini 3.x는 `thinkingConfig`를 받지 않는 모델이 있어 400이면 빼고 재시도한다.
- 콘텐츠 스크립트는 ES 모듈을 못 쓴다. 콘텐츠와 background가 같이 쓰는 순수 함수는 export 없는 클래식 스크립트로 `globalThis`에 달고(`lib/site-filter.js`·`place.js`·`shadow.js`), manifest `content_scripts`에서 `content.js` 앞에 둔다. 단위 테스트는 부수효과 import.
- 닫힌(closed) Shadow DOM은 지원하지 않는다. 열린 Shadow DOM 경로는 크롬 128+(`caretPositionFromPoint`의 `shadowRoots`)에서만 동작한다(`minimum_chrome_version`은 116, 낮으면 예전처럼). 하이라이트 색은 `content.css`와 `content.js` `HL_RULE` 두 곳에 있다.
- e2e 전용 코드(훅 콘텐츠 스크립트 `tests/e2e/hook-content.js`)는 `scripts/prepare-e2e.mjs`가 `.tmp/ext-e2e` 사본에만 넣는다. `extension/`에 테스트 코드를 넣지 않는다.

## API 키를 두는 곳

| 어디서 | 어디에 | 비고 |
| --- | --- | --- |
| CI (`smoke` 워크플로) | 저장소 Actions 비밀값 `GEMINI_API_KEY`, `GROQ_API_KEY`, `NVIDIA_API_KEY` | 수동 실행 전용. 넣기: 별도 터미널에서 `gh secret set <이름>` |
| 이 맥의 스크립트 | `~/.zshrc`의 `export ..._API_KEY=` | 별도 터미널에서 편집기로 넣는다 |
| 확장 | 설정 화면 → 제공자 → API 키 | 그 크롬 프로필에만 저장 |
| 서버 (L0 이후) | AWS SSM Parameter Store (T-401) | |

- 키 값을 대화·커밋·이슈·로그에 남기지 않는다. 대화의 `!` 명령으로 키를 넣지 말 것(기록에 남는다). 키 존재 여부는 값 없이 "있음/없음"만 확인한다.
- **저장소는 공개다.** 결제가 연결된 유료 키(OpenAI, Anthropic, AWS)는 암호화하더라도 저장소에 넣지 않는다.
- `extension/offscreen.js`의 `"Mistral3ForConditionalGeneration"`을 GitHub 비밀 탐지가 Mistral 키로 오인한 적이 있다(오탐으로 허용함). 같은 경고가 다시 뜨면 위치부터 확인한다.

## 원격 저장소 처음 연결 (한 번만)

```bash
git remote add origin <원격 주소>
git push -u origin main dev        # dev는 main과 같은 커밋에서 시작
gh auth login                      # GitHub. GitLab이면 glab auth login
```
GitHub이라면 `dev`를 기본 PR 대상으로 두고, `main`·`dev`에 브랜치 보호(직접 push 금지, `test` 체크 필수)를 걸어 둔다. CI는 `.github/workflows/ci.yml`.

## 작업 방식 (브랜치 → push → dev로 PR)

작업 하나 = 브랜치 하나 = PR 하나. `main`과 `dev`에는 직접 커밋·push하지 않는다.

```
origin/dev ──┬── task/T-101-provider-smoke ── PR → dev
             └── task/T-102-embedding-load ── PR → dev
(dev → main 병합은 사람이 한다)
```

1. **시작** (`/next-task`가 전부 대신한다) `git fetch origin` → `git switch -c task/<ID>-<영문-슬러그> origin/dev`. 작업 트리가 깨끗하지 않으면 멈추고 묻는다.
2. **고르기** `docs/TASKS.md`에서 상태가 `대기`이고 "먼저 끝나야 할 것"이 모두 `완료`(= dev에 병합됨)인 작업 중 가장 위의 것(`/next-task`). `결정 필요` 항목은 사용자에게 먼저 묻는다. 의존 작업이 `리뷰`(PR 열림, 미병합)면 그 위에 쌓지 말고 다른 작업을 고른다.
3. **구현** 완료 기준을 다시 읽고, 필요하면 테스트부터. 테스트 계획을 먼저 확인받고 싶으면 `/test-first <ID>`(계획 → 승인 → 실패하는 테스트부터, superpowers 스킬 사용). 순수 로직은 `tests/unit`, 확장 동작은 `tests/e2e`. 커밋은 작게 여러 번 해도 된다: `feat(T-105): ...`, `fix(T-105): ...`, `test(T-105): ...`, `docs(T-105): ...`.
4. **확인** `npm test` 통과. 검색·생성 품질에 영향을 주면 `npm run eval` 결과를 `docs/EVAL_LOG.md`에 한 줄. 설계를 바꾸면 `docs/decisions/`에 ADR.
5. **기록** `docs/TASKS.md`: 상태를 `리뷰`로, 작업 로그에 한 줄. 새로 발견한 문제는 새 T-번호로 추가.
6. **올리기** `git push -u origin <브랜치>` → `gh pr create --base dev --head <브랜치> --title "<ID> <작업 제목>" --body-file <본문>`(본문은 `.github/pull_request_template.md` 형식). 그다음 작업 로그의 PR 칸에 링크를 넣어 한 번 더 커밋·push. `gh`가 없으면 GitLab은 `glab mr create --target-branch dev`, 둘 다 없으면 브라우저에서 열 PR 주소를 알려 준다.
7. **병합 후** 다음 작업을 시작할 때, dev에 병합된 PR의 작업은 새 브랜치의 첫 커밋에서 `완료`로 바꾼다(`chore: 병합된 작업 상태 갱신`). 병합 여부는 `gh pr list --base dev --state merged`로 확인.

금지: `main`·`dev`로 push, `--force` push(`origin/dev`로 리베이스한 자기 작업 브랜치에만 `--force-with-lease` 허용), 남의 브랜치 수정, 테스트가 실패한 상태로 PR 열기(열어야 하면 Draft로 열고 본문에 실패 내용을 적는다).
