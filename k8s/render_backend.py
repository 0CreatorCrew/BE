"""배포할 때 k8s/backend.yaml에 이미지 주소를 채워 표준 출력으로 내보낸다.

비밀값은 다루지 않는다. 파드가 쿠버네티스 Secret(rds-credentials, app-secrets)에서 직접 읽는다.
사용: IMAGE=... python3 k8s/render_backend.py | kubectl apply -f -
"""

import os
import sys
from pathlib import Path

IMAGE_MARK = "IMAGE_PLACEHOLDER"


def main() -> int:
    text = (Path(__file__).parent / "backend.yaml").read_text(encoding="utf-8")

    unfilled = [n for n, line in enumerate(text.splitlines(), 1) if '"<채우기' in line]
    if unfilled:
        print(f"backend.yaml에 채우지 않은 값이 있습니다. 줄 번호: {unfilled}", file=sys.stderr)
        return 1

    image = os.environ.get("IMAGE")
    if not image:
        print("IMAGE 환경 변수가 없습니다.", file=sys.stderr)
        return 1
    if text.count(IMAGE_MARK) != 1:
        print("backend.yaml의 자리 표시가 바뀌었습니다.", file=sys.stderr)
        return 1

    sys.stdout.write(text.replace(IMAGE_MARK, image))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
