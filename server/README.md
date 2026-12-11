# analogy-api 서버

확장 `explain()`과 같은 모양의 비유 응답을 돌려주는 FastAPI 서버(T-402, ADR 0006). `/health`와 `POST /v1/analogy`가 있어요.

## 처음 한 번

```bash
cd server
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

## 테스트

```bash
cd server
.venv/bin/pytest -q
```

테스트는 API 키 없이 돌아요.

## 실행

```bash
cd server
.venv/bin/uvicorn app.main:app --reload --port 8000
curl localhost:8000/health
```

## 도커

```bash
cd server
cp .env.example .env              # 처음 한 번. 키는 .env에만 넣어요(커밋 안 함)
docker compose build
docker compose run --rm analogy-api python -m app.seed   # 처음 한 번: 검색 인덱스를 rag_storage 볼륨에 넣어요
docker compose up -d
curl -s localhost:8000/health     # "index": {"ready": true, ...} 이면 검색 준비 끝
docker compose down               # 볼륨(인덱스)은 남아요. 지우려면 docker compose down -v
```

- 검색 인덱스는 이름 있는 볼륨 `rag_storage`(컨테이너 `/data/rag_storage`, `LIGHTRAG_WORKING_DIR`)에 있어요. 서버와 시드가 같은 이미지·볼륨·`EMBEDDING_*`를 써서 어긋나지 않아요.
- 그래프 판본이나 임베딩 설정이 바뀌어 `/health`의 `index.reason`이 다시 시드하라고 하면 `docker compose run --rm analogy-api python -m app.seed --reset` 뒤 `docker compose restart`. 추출 워커가 켜져 있으면(`EXTRACT_OLLAMA_URL`) 리셋이 거절되니 `docker compose stop` → 리셋 → `docker compose start` 순서로 해요(아래 "추출 큐 워커").
- 포트는 기본으로 `127.0.0.1:8000`에만 열려요(맥에서 같은 망에 열지 않아요, 규칙 10). 서버(EC2)에서 바깥에 열어야 하면 `BIND_ADDR=0.0.0.0 docker compose up -d`.

- 공통 그래프는 저장소의 `extension/data/common/`을 컨테이너 `/data/common`에 읽기 전용으로 마운트하고, `COMMON_GRAPH_PATH=/data/common/maplestory.json`으로 가리켜요. 추상 태그는 같은 폴더의 `tags.json`(`TAGS_PATH`)에서 읽어 `load_common_graph`가 합쳐요(T-304).
- `.env`가 없으면 compose가 멈춰요(Compose v2.24 미만은 `env_file`의 `required: false`를 몰라요). `GEMINI_API_KEY=`를 비워 두어도 서버는 뜨고 `/health`는 200이에요.

## 확장에서 부르기(CORS·권한, T-141)

확장은 서비스 워커에서 `POST /v1/analogy`를 `content-type`·`X-Install-Token` 헤더로 불러요.

- **꼭 필요한 것은 확장의 서버 출처 권한이에요.** MV3 서비스 워커의 fetch는 그 출처 권한(host permission)이 있으면 CORS에 묶이지 않아요. 권한이 없으면 확장은 서버를 부르지 않고 이 기기에서 만들어요(`debug.server.reason = 'no-permission'`).
- **CORS는 권장하는 덧댐이지 접근 제어가 아니에요.** 브라우저 밖(curl 등)이나 권한 있는 확장은 CORS와 상관없이 부를 수 있어요. 실제 관문은 설치 토큰(`X-Install-Token`) + 토큰별 요청 한도(`RATE_LIMIT_PER_MIN`)예요. 웹 페이지가 사용자 브라우저를 빌려 부르는 일을 막으려고 기본은 닫아 두고 확장 출처만 열어요.

CORS 설정(기본은 닫힘, 아무 출처도 허용하지 않아요):

- 운영: `ALLOWED_ORIGINS=chrome-extension://<확장 id 32자>`처럼 확장 출처를 쉼표로 적어요. 웹스토어 확장 id와 개발용 압축해제 확장 id가 다르면 둘 다 적어요.
- 개발: `ALLOW_EXTENSION_ORIGINS=true`면 확장 id 형식(`^chrome-extension://[a-p]{32}$`) 전부를 허용해요. 운영에서는 켜지 않아요(아무 확장이나 이 서버를 부를 수 있어요).
- 허용 메서드는 `POST`, 헤더는 `content-type`·`x-install-token`뿐이에요. 쿠키는 쓰지 않아요.
- 응답 헤더는 `Retry-After`(429일 때)만 브라우저에 노출해요(T-160).
- 확장 쪽: 서버 주소는 `config/admin.json` 또는 정책(`chrome.storage.managed`의 `analogyServer.url`·`timeoutMs`, `managed_schema.json`)으로 줘요. 사용자는 설정 화면 "AI 제공자" 아래 `서버 주소 허용`으로 그 출처의 선택 권한을 한 번 허용해요.
- 도메인이 정해지면(T-401) 확장 `manifest.json`의 `host_permissions`에 그 서버 주소를 고정으로 넣어 허용 단계를 없애요.

로컬에서 확장과 함께 확인:

```bash
cd server
LIGHTRAG_WORKING_DIR=/tmp/rag .venv/bin/python -m app.seed --reset
ALLOW_EXTENSION_ORIGINS=true LIGHTRAG_WORKING_DIR=/tmp/rag .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8770
```

`--host 127.0.0.1`로만 열어요(규칙 10). 확장 `admin.json`의 `analogyServer.url`을 `http://127.0.0.1:8770`으로 두고 설정 화면에서 허용하면 말풍선 아래에 `서버`가 보여요.

## 공통 그래프 주입(시드)

```bash
cd server
.venv/bin/python -m app.seed      # 기본: 해시 임베딩, server/rag_storage/ 에 저장
EMBEDDING_PROVIDER=ollama .venv/bin/python -m app.seed   # 맥의 Ollama bge-m3로
.venv/bin/python -m app.seed --reset   # 워크스페이스 폴더를 지우고 새로(그래프 판본·임베딩이 바뀌었을 때)
```

- 공통 그래프(`COMMON_GRAPH_PATH` + 태그 파일 `TAGS_PATH`)를 LightRAG 사용자 정의 KG로 바꿔 넣어요(태그 18 + 노드 18 = 엔티티 36). 끝나면 한 줄 요약(엔티티·관계 수, 워크스페이스, 작업 디렉터리)을 찍어요.
- 다시 돌려도 같아요. LightRAG가 같은 이름의 엔티티·관계를 덮어써서 설명이 겹치지 않아요.
- 시드는 덮어쓰기만 하고 지우지 않아요. 공통 그래프 `version`이 바뀌거나 노드·태그를 지우거나 이름을 바꾸면 `--reset`으로 작업 디렉터리(`LIGHTRAG_WORKING_DIR/WORKSPACE/`)를 지우고 다시 넣어요.
- 시드가 끝나면 워크스페이스 폴더에 `seed-meta.json`(그래프 판본 `그래프+태그`, 임베딩 공급자·모델·차원, 시드 시각)을 남겨요(임시 파일에 쓰고 이름 바꾸기). 시드를 시작할 때 옛 기록을 지우므로 중간에 실패하면 기록이 없어요(T-140).
- 서버는 인덱스를 열기 전에 `seed-meta.json`을 지금 설정(`WORKSPACE_VERSION`, `EMBEDDING_*`)과 비교해요. 없거나(옛 인덱스) 다르면 열지 않고 `/v1/analogy`가 503("검색 인덱스가 아직 준비되지 않았어요."), `/health`의 `index`가 `{"ready": false, "reason": ...}`예요. 이유와 다시 시드 명령은 `index.reason`과 서버 로그에 있어요(경로는 로그에만).
- `--reset` 없이 시드 기록이 없거나 지금 설정과 다른 인덱스 위에 넣으려 하면 시드가 아무것도 건드리지 않고 멈춰요(`--reset`을 쓰라고 알려 줘요). 그래프 판본을 모를 때도 멈춰요.
- `WORKSPACE`는 영문·숫자·`_`·`-`만 돼요. `--reset`은 `LIGHTRAG_WORKING_DIR` 바로 아래 그 폴더만 지우고, 심볼릭 링크면 거절해요.
- `--reset`은 그 폴더(`WORKSPACE`)의 추출 큐(`extract-queue.json`)는 지우지 않고 되살려요(T-161, 아래 "추출 큐 워커").
- Ollama 응답 벡터 차원이 `EMBEDDING_DIM`과 다르면 시드가 한국어 오류로 멈춰요.
- LLM은 부르지 않아요. LightRAG가 LLM을 부르려 하면 오류로 멈춰요(버그라는 뜻이에요).
- 해시 임베딩은 네트워크 없이 도는 개발·테스트용이에요. 실제 검색 품질은 `ollama`로 넣은 인덱스로 봐요. 임베딩을 바꾸면 작업 디렉터리를 지우고 다시 넣어요(벡터 차원·모델이 섞이면 안 돼요).
- `server/rag_storage/`는 커밋하지 않고 도커 이미지에도 넣지 않아요.
- 서버는 `LIGHTRAG_WORKING_DIR/WORKSPACE/`에 인덱스 파일(`graph_chunk_entity_relation.graphml`, `vdb_entities.json`)이 있으면 첫 검색 때 LightRAG를 한 번 열어 써요. 없으면 `/v1/analogy`가 503("검색 인덱스가 아직 준비되지 않았어요.", 시드 명령은 `/health`의 `index.reason`)이고, 서버가 뜬 뒤 처음 시드하면 재시작 없이 잡아요. 다만 서버가 인덱스를 한 번 연 뒤에 다시 시드했다면 서버를 재시작해야 새 인덱스를 읽어요. 서버와 시드의 `EMBEDDING_*` 설정이 같아야 해요(다르면 위 503).

## 후보 순위(T-183)

`/v1/analogy`가 비유 LLM에 넘길 후보 3개를 고르는 방식이에요.

기본은 `RANK_MODE=score` + `QUERY_MODE=sentence` + `RESCORE_EMBEDDER=e5` + `RESCORE_POOL=graph`예요(2026-12-12 판정, ADR 0006 "e5 점수 순위"). 브라우저 확장과 같은 벡터·같은 점수식이라 같은 문장이면 같은 후보가 나오고, 호버 검색이 맥 Ollama를 부르지 않아요(규칙 8). bge-m3 점수 순위로 되돌리려면 `RESCORE_EMBEDDER=index RESCORE_POOL=lightrag`(도커는 `SERVER_TARGET=app`도), T-142 방식까지 되돌리려면 `RANK_MODE=context QUERY_MODE=keywords`.

- `/health`의 `rank`에 `{mode, embedder, pool, ready, reason}`이 있어요. 기본(e5)인데 `node`·모델·`node_modules`가 없으면 `ready: false`와 할 일이 `reason`에 나오고, `/v1/analogy`는 503("검색 모델이 아직 준비되지 않았어요.")이에요. 순위가 브라우저와 달라지므로 bge-m3로 몰래 바꾸지 않아요.
- 검색 인덱스(시드)는 `RESCORE_POOL=graph`여도 지금처럼 있어야 해요(없으면 503).

- `RANK_MODE=context`: LightRAG hybrid 맥락의 개체 등장 순서(T-142까지). 점수는 순위로 매긴 1.0·0.9·0.8이에요.
- `RANK_MODE=score`: LightRAG에서 개체를 넓게(`RESCORE_POOL_K`, 기본 80) 받아, 그 노드들을 인덱스와 같은 임베딩(bge-m3)으로 브라우저와 같은 점수식으로 다시 매겨요(`app/rescore.py`). 점수 = 직접 유사도 × `directWeight` + 최고 태그 유사도(− `tagPenalty`) × `tagWeight` + 별칭 가산(`aliasBoost`, 약한 별칭은 메이플 단서가 있을 때만). 값은 확장 `config/admin.json`의 `retrieval`을 그대로 읽어요(`ADMIN_CONFIG_PATH`, 도커는 compose가 읽기 전용으로 마운트). 임베딩 글(노드: 태그 설명 + 예문 + 라벨 + 사실, 태그: 설명 + 예문)도 확장 `embedItems`와 같아요. 그래프 벡터는 첫 검색 때 한 글씩 임베딩해 메모리에 둬요(약 180개, 맥 Ollama로 수 초).
- `RESCORE_POOL=graph`(기본)면 LightRAG에 묻지 않고 공통 그래프 전체를 점수로 매겨요. `lightrag`면 LightRAG 맥락의 노드만 매기는데, 지금 그래프 크기에서는 1위가 늘 그 안에 있어 hit@1이 같고, 질의 임베딩 때문에 호버마다 인덱스 임베딩(맥 bge-m3)을 불러요.
- `QUERY_MODE=keywords`: Gemini 키워드(hl·ll)로 LightRAG를 찾아요. `QUERY_MODE=sentence`: 키워드 LLM을 부르지 않고 문장 자체를 hl·ll로 넘겨요(호버당 LLM 호출 1번). `score`에서는 1위가 늘 LightRAG 후보 모음 안에 있어 두 질의의 순위가 같았어요.
- `RESCORE_EMBEDDER`(T-241): 점수 순위에 쓰는 임베딩이에요. `e5`(기본)는 확장과 같은 `Xenova/multilingual-e5-base` q8, `index`는 인덱스와 같은 임베딩(`EMBEDDING_*`, bge-m3)이에요.
  - `e5`는 Node 보조 프로세스(`e5/embed.mjs`)가 확장 오프스크린과 같은 onnxruntime-web(WASM, 스레드 1개)·토크나이저·풀링으로 질의를 임베딩해요. 네이티브 onnxruntime(파이썬·Node)은 q8 결과가 달라(코사인 0.94~1.0) 쓰지 않아요(ADR 0011). 그래프 글은 확장 미리 계산 벡터(`extension/data/vectors/<관심사>.json`, `VECTORS_PATH`, 기본은 공통 그래프 폴더 옆 `vectors/`)를 쓰고, 없는 글만 임베딩해요. 그래서 같은 문장이면 브라우저와 같은 후보 순위가 나와요.
  - 필요한 것: `node`(22, `E5_NODE`), `e5/` 옆이나 저장소 루트의 `node_modules`(onnxruntime-web·@huggingface/tokenizers, 판본은 `e5/package.json`이 루트 package-lock과 같게 고정), 모델 폴더(`E5_MODEL_DIR`, 기본은 평가 도구가 받아 둔 `node_modules/@huggingface/transformers/.cache/Xenova/multilingual-e5-base`). 모델만 따로 받으려면 `.venv/bin/python e5/fetch_model.py <폴더>`(커밋·sha256 고정).
  - 도커 기본 대상(`e5`)에 다 들어 있어요(`docker compose build`). 이미지에 Node(122MB)·의존성(23MB)·모델(283MB)이 들어가 `app` 대상 435MB → `e5` 대상 875MB예요(2026-12-12 `docker images`, arm64). 보조 프로세스 메모리는 컨테이너(리눅스 arm64)에서 최대 약 1.6GB, 모델을 읽은 뒤 약 1.2~1.5GB(WASM 메모리는 줄지 않아요)이고, 질의 한 문장 약 0.15초예요. t4g.medium(4GB)에는 들어가지만 여유를 보고 써요.
  - 평가: `RESCORE_EMBEDDER=e5 .venv/bin/python -m tools.rescore_eval`(HTTP·비유 LLM 없이 같은 함수로 평가셋·검증·홀드아웃, `--lightrag`면 시드 인덱스의 후보 모음, `--compare 기준.json`이면 문장별 회귀).
- 응답 `debug.rank`에 `{mode, query}`가 찍혀요. 파이썬 점수식이 확장 `retrieve()`와 같은지는 `tests/test_rescore.py`가 기준 파일(`tests/fixtures/rescore_parity.json`, 확장 `tests/unit/rescore-parity.test.mjs`가 만듦)로 확인해요. `retrieval.js` 점수식을 바꾸면 `RESCORE_PARITY_WRITE=1 node --test tests/unit/rescore-parity.test.mjs`로 다시 만들고 `rescore.py`도 같이 고쳐요.

## 추출 큐 워커(T-414, 서버에 붙임 T-161)

`EXTRACT_OLLAMA_URL`이 있으면 서버(`uvicorn app.main:app`)가 뜰 때 주기 루프(`run_forever`, `EXTRACT_INTERVAL_S`마다)를 백그라운드로 돌려요. 따로 띄울 프로세스는 없어요. 아래 CLI는 큐에 넣기·상태 보기·손으로 창 한 번 돌리기용이에요.

```bash
cd server
.venv/bin/python -m app.extract_worker --enqueue 문서.txt [--workspace u_xxx] [--doc-id 출처]   # 청크로 나눠 큐에(기본 docId: file:<절대 경로>)
.venv/bin/python -m app.extract_worker --status    # 워크스페이스별 pending·running·done·failed(포기) 개수
EXTRACT_OLLAMA_URL=http://<맥 테일넷 주소>:11434 .venv/bin/python -m app.extract_worker --once   # 창 한 번
```

- 큐는 워크스페이스 폴더의 `extract-queue.json`(임시 파일에 쓰고 이름 바꾸기, 경로는 시드와 같은 안전 검사). 청크는 1,200자·겹침 100자, 빈 줄 문단 기준. 청크 id는 문서 id와 청크 글로 만들어요(`<sha1(docId) 10자>-<sha1(글) 16자>`, 위치 번호 없음, T-162). 그래서 문서 앞부분을 고쳐도 바뀌지 않은 청크는 같은 id라 다시 넣지 않고, 같은 문서 안 똑같은 글의 청크는 하나만 들어가요. T-162 전 형식 id(`<10>-<번호 4자리>-<10>`)가 든 큐 파일도 그대로 읽어요.
- 같은 `docId`를 다시 넣으면 새 판본에 없는 그 문서의 기존 청크 중 `pending`·`failed`는 큐에서 빼고, `done`·`running`은 남기되 `stale: true`로 표시해요(다시 추출하지 않아요). LightRAG에서 낡은 청크를 지우는 건 T-421(`adelete_by_doc_id`)에서 해요. CLI는 넣은 수·뺀 수·낡음 표시 수를 한 줄로 알려 줘요. 빈 문서(공백뿐)는 큐를 건드리지 않고 "빈 문서는 넣을 수 없어요."로 거절해요(CLI는 0이 아닌 종료 코드).
- `--doc-id`가 없으면 `file:` + 파일의 절대 경로(정규화)를 써요(이름만 같은 다른 폴더 파일과 겹치지 않게). 운영에서는 `--doc-id <출처 URL>#<판본>`을 줘요.
- 창마다 맥에 `GET /api/tags`(2초)로 묻고, 답하면 청크를 하나씩(동시 1) `/api/chat`(JSON 모드, `num_ctx` 16384, 600초)으로 추출해요. 목록 밖 추상구조는 버리고(`filter_extraction`, 규칙 9) 삽입 콜백이 끝나야 `done`이에요.
- 맥 추출은 기본 2단계예요(`EXTRACT_STEPS=two`, T-233). (1) 엔티티·관계 추출 → 프롬프트 예시를 베낀 엔티티·관계를 버림(`filter_example_copies`) → (2) 게임시스템 개념마다 짧은 프롬프트로 통제 어휘 태그만 물어, 확신 0.7 이상이고 근거 구절이 원문에 그대로 있는 답만 개념당 2개까지 `개념 → 태그` 관계로 더해요(이미 있는 엔티티·관계는 겹쳐 넣지 않음). 2단계 프롬프트는 기본 v2예요(`EXTRACT_TAG_PROMPT=v2`, T-236): 답마다 근거 구절이 말하는 대상(`subject`)을 받아, 물은 개념의 이름·별칭과 맞을 때만 이어요(같은 청크의 다른 개념 이야기를 붙이는 틀린 연결을 막음). `v1`이면 T-233 그대로예요. (3) 마지막으로 1단계가 직접 만든 태그 관계와 2단계 연결마다 확인 호출을 한 번 더 해, 그 개념 자체의 규칙이라는 답(ok·확신 0.7 이상·근거 구절이 원문에 있음·`subject`가 그 개념)이 나온 것만 남겨요(`EXTRACT_STEP1_TAGS=verify-all`, T-238, 확인에 청크당 약 45초 더, 확인 답이 JSON이 아니면 그 관계는 버림). 1단계 관계와 2단계 연결이 같은 짝은 확인 없이 남기고, 같은 짝은 청크에서 한 번만 확인해요(`EXTRACT_VERIFY_AGREE=true`, T-240). 2단계 답이 JSON이 아니면 그 개념만 건너뛰고, 2단계 중 연결이 끊기면 1단계와 같이 청크 실패·창 멈춤이에요. 청크당 약 164초(1단계 121 + 2단계 43, 맥 실측). `EXTRACT_STEPS=one`이면 옛 방식(추출 한 번)이에요. 클라우드 대체는 단계 설정과 상관없이 추출 한 번이에요.
- 처리 중 연결이 끊기면 그 청크를 `failed`로 두고 이번 창을 멈춰요. 다음 창에 다시 해요. 응답 파싱 실패는 그 청크만 `failed`. Ollama가 4xx(모델 이름이 틀림 등)로 답하거나 클라우드가 4xx(키 오류 등)로 답하면 설정 오류라 시도 수·하루 사용 수를 쓰지 않고 창만 멈춰요(`lastError`에 안내, 5xx는 연결 실패와 같음). `EXTRACT_MAX_ATTEMPTS`번 실패하면 포기(`--status`의 "포기").
- 프로세스가 죽어 `running`으로 남은 청크는 워커를 시작할 때(`--once`, 주기 루프) `pending`으로 돌려요. 시도 수는 그대로라 처리 중 프로세스를 죽이는 청크도 상한에서 멈춰요(포기).
- 잠금: 큐를 읽고-고치고-쓰는 동안 큐 파일 옆 `extract-queue.lock`(`fcntl.flock`)을 쥐어요. 그래서 서버 안 워커가 도는 중에 `--enqueue`·`--status`를 써도 청크를 잃지 않아요(잠깐 기다릴 수 있어요). `--once`와 주기 루프는 작업 디렉터리의 `worker.lock`도 기다리지 않고 잡아요. 다른 워커가 쥐고 있으면 "다른 추출 워커가 이미 돌고 있어요."로 거절해요(running 복구가 남의 처리 중 청크를 건드리지 않게).
- 큐 파일이 깨진 워크스페이스는 그 워크스페이스만 건너뛰고(로그·`--status`에 안내) 나머지는 계속해요. 파일은 비우지 않아요.
- 큐에서 청크 id 모양이 안전하지 않거나 워크스페이스가 맞지 않는 청크는 포기로 표시하고 건너뛰어요.
- `EXTRACT_OLLAMA_URL`이 비어 있으면 워커 전체가 꺼져요(클라우드 대체 포함). `EXTRACT_FALLBACK=cloud`면 맥 주소가 있고 맥이 답하지 않을 때만 사용자 워크스페이스 청크를 서버 LLM(Gemini, `GEMINI_API_KEY`, 요청 타임아웃 `EXTRACT_CLOUD_TIMEOUT_S`)으로 추출해요. 하루(UTC) `EXTRACT_CLOUD_DAILY_CAP`개까지, 사용 수는 작업 디렉터리의 `extract-usage.json`. 이 파일이 있는데 깨졌거나 모양이 다르면 그날은 상한에 닿은 것으로 보고(클라우드 대체 안 함) 경고 로그를 남겨요. 파일은 덮어쓰지 않으니 확인한 뒤 고치거나 지워 주세요(없으면 0부터). 공통 워크스페이스(대소문자 무시로 `common_`·`common-`으로 시작하거나 이름이 `common`)는 늘 맥만.
- 실제 LightRAG 삽입은 T-421에서 이어요. 지금은 서버 안 루프도 `--once`도 결과를 `<워크스페이스>/extract-results/<청크 id>.json`에 남겨요.
- 서버 안 루프(T-161): 서버가 뜰 때 `worker.lock`을 잡고 `running` 복구 뒤 창을 열어요. 잠금을 이미 `--once`나 다른 프로세스(uvicorn 워커 여럿 등)가 쥐고 있으면 경고 로그만 남기고 워커 없이 떠요(서버는 정상). 서버를 멈추면 루프를 취소하고, 진행 중인 큐 파일 작업이 끝나길(최대 10초) 기다린 뒤 잠금을 풀어요(처리 중이던 청크는 다음 시작 때 `pending`으로). 워커 오류로 서버가 죽지 않아요. 큐 잠금·파일 입출력은 이벤트 루프 밖 스레드에서 해서, `--enqueue`가 큐 잠금을 쥐고 있어도 `/health`·`/v1/analogy`는 기다리지 않아요.
- `/health`의 `extract`: `{"enabled": EXTRACT_OLLAMA_URL이 있음, "running": 이 서버가 워커 잠금을 잡고 도는 중}`. 맥 주소·큐 내용은 내보내지 않아요(규칙 10). 개수는 `--status`로 봐요.
- `seed --reset`과 큐(T-161): 리셋은 리셋하는 워크스페이스(`WORKSPACE`, `settings.workspace`) 하나의 큐만 다뤄요(`EXTRACT_WORKSPACES`의 다른 워크스페이스는 건드리지 않아요). 큐 잠금을 쥔 채 그 폴더에서 `extract-queue.json`·`extract-queue.lock`만 남기고 나머지를 지운 뒤, 같은 잠금 아래 큐를 제자리에서 고쳐 써요(임시 파일 → 이름 바꾸기). 중간에 실패해도 원래 큐 파일이 남고, 리셋 중 `--enqueue`는 잠금을 기다렸다가 되살린 큐 뒤에 붙어요. 인덱스가 지워졌으니 `done` 청크는 `pending`(시도 0)으로 돌아가 다시 추출·삽입되고, `failed`(포기 포함)·`pending`은 그대로예요. `stale` 표시된 청크는 상태와 상관없이 큐에서 빠져요(T-162). `extract-results/`는 인덱스와 함께 지워져요. 추출 워커가 돌고 있으면(서버 실행 중) "추출 워커가 돌고 있어 리셋할 수 없어요. 서버를 멈춘 뒤 다시 해 주세요."로, 큐 파일이 깨졌으면 그 경로와 함께 거절하고 아무것도 지우지 않아요.
- 맥 포트는 테일넷에만(규칙 10, T-411). `EXTRACT_OLLAMA_URL`이 비면 맥 추출은 꺼져 있어요.

## 환경변수

| 이름 | 기본값 | 설명 |
| --- | --- | --- |
| `GEMINI_API_KEY` | 없음 | 없어도 서버는 떠요. 로컬은 셸 환경, 도커는 `server/.env`(커밋 안 함)에서 읽어요. |
| `WORKSPACE` | `common_maplestory` | LightRAG 워크스페이스 이름 |
| `WORKSPACE_VERSION` | `그래프 version+태그 version`(태그가 그래프 안에 있거나 태그 파일을 못 읽으면 그래프 version만) | 캐시 키에 붙는 판본. 태그만 바뀌어도 캐시가 갈려요(T-304) |
| `RATE_LIMIT_PER_MIN` | `30` | 설치 토큰별 분당 요청 한도. 넘으면 429 + `Retry-After`(다시 받아 줄 때까지 남은 정수 초, T-160) |
| `COMMON_GRAPH_PATH` | 저장소의 `extension/data/common/maplestory.json` | 실행 위치(cwd)와 무관하게 저장소 루트 기준으로 찾아요. 도커에서는 compose가 `/data/common/maplestory.json`으로 지정해요. |
| `TAGS_PATH` | 공통 그래프 파일 옆 `tags.json` | 추상 태그(통제 어휘)의 원본(T-304, ADR 0012). 그래프에 `tags`가 이미 있으면 읽지 않아요. 도커에서는 `/data/common/tags.json`. |
| `LIGHTRAG_WORKING_DIR` | `server/rag_storage` | LightRAG 인덱스 폴더. 아래에 워크스페이스별 폴더가 생겨요. 도커에서는 볼륨 `rag_storage`의 `/data/rag_storage`. |
| `EMBEDDING_PROVIDER` | `hash` | `hash`(네트워크 없음) 또는 `ollama` |
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Ollama 주소. 맥은 테일넷(`tailscale serve`)으로만 열어요(규칙 10). |
| `EMBEDDING_MODEL` | `bge-m3` | Ollama 임베딩 모델 |
| `EMBEDDING_DIM` | `1024` | 임베딩 차원(bge-m3 = 1024) |
| `BIND_ADDR` | `127.0.0.1` | 도커 compose만. 포트 8000을 열 주소 |
| `ALLOWED_ORIGINS` | 없음(허용 없음) | CORS 허용 출처, 쉼표 구분. 운영은 확장 출처 `chrome-extension://<id>`(T-141). 덧댐일 뿐 접근 제어는 설치 토큰 + 요청 한도 |
| `ALLOW_EXTENSION_ORIGINS` | `false` | `true`면 모든 확장 id 형식 허용. 개발용, 운영에서는 끄기 |
| `EXTRACT_OLLAMA_URL` | 없음(꺼짐) | 추출 큐 워커가 부를 맥 Ollama 주소(테일넷, T-414) |
| `EXTRACT_MODEL` | `gemma4:12b` | 맥 추출 모델 |
| `EXTRACT_WINDOW` | 없음(늘 열림) | 추출 시간창(서버 시간대), 예 `12:10-13:00,23:00-07:00` |
| `EXTRACT_INTERVAL_S` | `300` | 주기 루프 간격(초) |
| `EXTRACT_MAX_ATTEMPTS` | `5` | 청크당 시도 상한 |
| `EXTRACT_FALLBACK` | `none` | `cloud`면 맥이 꺼졌을 때 사용자 워크스페이스만 클라우드 추출 |
| `EXTRACT_CLOUD_DAILY_CAP` | `50` | 클라우드 추출 하루(UTC) 청크 상한 |
| `EXTRACT_CLOUD_TIMEOUT_S` | `120` | 클라우드 추출(Gemini) 요청 타임아웃(초). 호버 요청 타임아웃(30초)과 따로 |
| `EXTRACT_STEPS` | `two` | 맥 추출 단계. `two` = 추출 + 게임시스템마다 태그 연결(T-233), `one` = 추출 한 번 |
| `EXTRACT_TAG_PROMPT` | `v2` | 2단계 태그 연결 프롬프트. `v2` = 근거 대상(subject)이 물은 개념과 맞는 답만(T-236), `v1` = T-233 그대로 |
| `EXTRACT_STEP1_TAGS` | `verify-all` | 태그 관계 확인(T-238). `verify-all` = 1단계가 만든 태그 관계와 2단계 연결 모두 확인 호출로 다시 묻고 맞는 것만, `verify` = 1단계 관계만 확인, `drop` = 1단계 태그 관계를 버리고 2단계만, `keep` = T-236 그대로 |
| `EXTRACT_VERIFY_PROMPT` | `v2` | 확인 호출 프롬프트(T-238). `v2` = 레벨 달성 해금·하위 항목 subject 규칙 더함, `v1` = 처음 판, `v3` = 근거 구절을 먼저 쓰고 ok를 마지막에(T-240, 고정본 맞는 연결은 늘지만 홀드아웃에서 틀린 연결만 늘어 기본 아님) |
| `EXTRACT_VERIFY_AGREE` | `true` | 두 호출 일치(T-240). `verify-all`에서 1단계 관계와 2단계 연결이 같은 짝은 확인 호출 없이 남김. `false`면 T-238 그대로 |
| `EXTRACT_TAG_TYPES` | `system` | 2단계로 물을 개념(T-240). `system` = 게임시스템만, `wide` = 규칙처럼 쓰인 아이템·지역·재화도(`strict`와 같이 쓰면 정밀도 83%·84%지만 더한 연결의 60%만 맞고 청크당 약 65초 더 들어 기본 아님) |
| `EXTRACT_SUBJECT_MATCH` | `contain` | subject 맞추기(T-240). `contain` = 글자가 겹치면 맞음, `strict` = 개념 이름이 낱말로 들 때만("메소마켓" → 메소 막음, `wide`와 같이 쓸 때 정밀도를 지킴, 게임시스템만 물을 때는 홀드아웃에서 맞는 연결 하나를 버려 기본 아님) |
| `EXTRACT_WORKSPACES` | `WORKSPACE` | 워커가 도는 워크스페이스, 쉼표 구분 |
| `RANK_MODE` | `score` | 후보 순위. `context` = LightRAG 맥락 순서, `score` = 브라우저와 같은 점수식(T-183, 위 "후보 순위") |
| `QUERY_MODE` | `sentence` | 검색 질의. `keywords` = Gemini 키워드, `sentence` = 문장 자체(키워드 LLM 안 부름) |
| `RESCORE_POOL` | `lightrag` | `score`의 후보 모음. `lightrag` = LightRAG 맥락의 노드, `graph` = 공통 그래프 전체 |
| `RESCORE_POOL_K` | `80` | `score`에서 LightRAG에 달라고 할 개체 수(`QueryParam.top_k`) |
| `ADMIN_CONFIG_PATH` | 저장소의 `extension/config/admin.json` | 점수식 값(`retrieval`). 못 읽으면 경고하고 기본값(0.45/0.55, 감점·별칭 가산 없음). 도커는 `/data/config/admin.json` |
