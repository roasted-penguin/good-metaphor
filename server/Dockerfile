# 대상(target) 두 가지(T-241):
#   app(기본, 마지막 단계) = 서버만. RESCORE_EMBEDDER=index(인덱스 임베딩으로 점수 순위)
#   e5 = app + Node·onnxruntime-web·e5-base q8 모델. RESCORE_EMBEDDER=e5(브라우저와 같은 벡터로 점수 순위)
#        docker compose는 SERVER_TARGET=e5 로 고른다. 이미지가 약 420MB 커진다(ADR 0006 "e5 점수 순위")

# --- e5 보조 프로세스 의존성(onnxruntime-web·토크나이저, 확장과 같은 판본, package-lock 고정) ---
FROM node:22-slim AS e5-node
WORKDIR /opt/e5
COPY e5/package.json e5/package-lock.json e5/embed.mjs ./
# WASM 실행에 쓰는 세 파일만 남긴다(나머지 변형·소스 맵이 100MB 넘는다)
RUN npm ci --omit=dev --no-audit --no-fund \
 && find node_modules/onnxruntime-web/dist -type f \
      ! -name 'ort.wasm.bundle.min.mjs' ! -name 'ort-wasm-simd-threaded.mjs' ! -name 'ort-wasm-simd-threaded.wasm' -delete \
 && rm -rf node_modules/onnxruntime-web/lib node_modules/onnxruntime-web/docs

# --- e5 모델 파일(Hugging Face 커밋 고정 + sha256 확인) ---
FROM python:3.12-slim AS e5-model
COPY e5/fetch_model.py /tmp/fetch_model.py
RUN python /tmp/fetch_model.py /opt/e5-model

# --- 서버 ---
FROM python:3.12-slim AS app

WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# --- 서버 + e5 ---
FROM app AS e5
COPY --from=e5-node /usr/local/bin/node /usr/local/bin/node
# app/e5.py는 ../e5/embed.mjs(= /srv/e5/embed.mjs)를 띄운다. node_modules는 그 옆
COPY --from=e5-node /opt/e5 /srv/e5
COPY --from=e5-model /opt/e5-model /opt/e5-model
ENV E5_MODEL_DIR=/opt/e5-model

# 기본 대상은 서버만(빌드에 대상을 주지 않으면 마지막 단계를 쓴다)
FROM app
