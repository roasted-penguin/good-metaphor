"""테스트용 가짜 e5 보조 프로세스(server/e5/embed.mjs와 같은 줄 프로토콜). 노드 없이 돈다.

글자 수를 첫 칸에 넣은 3차원 벡터를 돌려준다. 글이 "!crash"면 바로 끝나고, "!error"면 오류 줄을 쓴다.
FAKE_E5_NOT_READY가 있으면 준비 줄 대신 오류 줄을 쓰고 끝난다.
"""
import json
import os
import sys

if os.environ.get("FAKE_E5_NOT_READY"):
    print(json.dumps({"error": "모델 없음"}), flush=True)
    sys.exit(2)
print(json.dumps({"ready": True, "model": "fake", "pid": os.getpid()}), flush=True)
for line in sys.stdin:
    text = json.loads(line)["text"]
    if text == "!crash":
        sys.exit(1)
    if text == "!error":
        print(json.dumps({"error": "실패"}), flush=True)
        continue
    print(json.dumps({"vec": [float(len(text)), 1.0, float(os.getpid() % 1000)]}), flush=True)
