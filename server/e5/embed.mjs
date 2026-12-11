// 서버 점수 순위용 e5 임베딩 보조 프로세스(T-241). 브라우저 확장 오프스크린과 같은 벡터를 낸다.
// 확장은 transformers.js가 onnxruntime-web(WASM, 스레드 1개)로 Xenova/multilingual-e5-base q8을 돌린다.
// 같은 q8 모델도 네이티브 onnxruntime(파이썬·Node)은 int8 커널이 달라 벡터가 다르다(코사인 0.94~1.0, ADR 0011).
// 그래서 여기서도 onnxruntime-web WASM을 Node에서 그대로 쓰고, 토크나이저도 transformers.js가 쓰는
// @huggingface/tokenizers, 풀링·정규화도 transformers.js mean_pooling·normalize와 같은 순서로 계산한다.
// 2026-12-12 확인: 그래프 글 179개 모두 확장 미리 계산 벡터(extension/data/vectors)와 비트 단위로 같았다.
//
// 프로토콜: 표준 입력 한 줄 = {"text": "..."}(접두어까지 붙인 글), 표준 출력 한 줄 = {"vec": [...]} 또는 {"error": "..."}.
// 준비가 끝나면 {"ready": true, "model": ...}를 한 줄 먼저 쓴다. 한 번에 한 글만(묶음 없음, ADR 0011).
// 환경변수: E5_MODEL_DIR(tokenizer.json·tokenizer_config.json·onnx/model_quantized.onnx가 있는 폴더)
import { readFileSync } from 'node:fs';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import * as ort from 'onnxruntime-web/wasm';
import { Tokenizer } from '@huggingface/tokenizers';

const MODEL_DIR = process.env.E5_MODEL_DIR;
if (!MODEL_DIR) {
  process.stdout.write(JSON.stringify({ error: 'E5_MODEL_DIR가 없어요' }) + '\n');
  process.exit(2);
}

// 확장 오프스크린과 같게 스레드 1개(numThreads = 1)
ort.env.wasm.numThreads = 1;
ort.env.wasm.wasmPaths = dirname(fileURLToPath(import.meta.resolve('onnxruntime-web/ort-wasm-simd-threaded.wasm'))) + '/';

const readJson = p => JSON.parse(readFileSync(p, 'utf8'));
const tokConfig = readJson(join(MODEL_DIR, 'tokenizer_config.json'));
const tokenizer = new Tokenizer(readJson(join(MODEL_DIR, 'tokenizer.json')), tokConfig);
const maxLen = tokConfig.model_max_length ?? 512;
const session = await ort.InferenceSession.create(readFileSync(join(MODEL_DIR, 'onnx', 'model_quantized.onnx')), { executionProviders: ['wasm'] });
const outName = session.outputNames[0];

async function embed(text) {
  // transformers.js와 같다: 특수 토큰을 붙이고, 길면 앞에서 maxLen개만 남긴다(truncateHelper)
  let ids = tokenizer.encode(text).ids;
  if (ids.length > maxLen) ids = ids.slice(0, maxLen);
  const n = ids.length;
  const feeds = {
    input_ids: new ort.Tensor('int64', BigInt64Array.from(ids, BigInt), [1, n]),
    attention_mask: new ort.Tensor('int64', new BigInt64Array(n).fill(1n), [1, n])
  };
  if (session.inputNames.includes('token_type_ids')) feeds.token_type_ids = new ort.Tensor('int64', new BigInt64Array(n), [1, n]);
  const h = (await session.run(feeds))[outName].data;
  const d = h.length / n;
  // mean_pooling: 차원마다 배정밀도로 더해 나눈 뒤 Float32Array에 담는다
  const v = new Float32Array(d);
  for (let k = 0; k < d; k++) {
    let sum = 0;
    for (let j = 0; j < n; j++) sum += h[j * d + k];
    v[k] = sum / n;
  }
  // normalize: 제곱합을 Float32Array 한 칸에 쌓고(매번 f32 반올림) 제곱근도 f32, 나눈 값도 f32
  const acc = new Float32Array(1);
  for (let k = 0; k < d; k++) acc[0] = acc[0] + v[k] ** 2;
  acc[0] = acc[0] ** 0.5;
  for (let k = 0; k < d; k++) v[k] /= acc[0];
  return Array.from(v);
}

const out = obj => process.stdout.write(JSON.stringify(obj) + '\n');
out({ ready: true, model: 'Xenova/multilingual-e5-base@q8', runtime: `onnxruntime-web ${ort.env.versions?.web ?? ''}`.trim() });

// 한 줄씩 차례로 처리한다(동시에 둘을 돌리지 않는다)
let chain = Promise.resolve();
createInterface({ input: process.stdin }).on('line', line => {
  chain = chain.then(async () => {
    try {
      const { text } = JSON.parse(line);
      if (typeof text !== 'string') throw new Error('text가 문자열이 아니에요');
      out({ vec: await embed(text) });
    } catch (e) {
      out({ error: String(e?.message || e) });
    }
  });
});
