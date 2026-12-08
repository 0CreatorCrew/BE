# 백엔드 이미지. 1단계에서 라이브러리와 임베딩 모델을 받고, 2단계에는 실행에 필요한 것만 옮긴다.
FROM python:3.12-slim AS build
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
RUN pip install --no-cache-dir uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
# 임베딩 모델을 이미지 안에 넣는다. 안 넣으면 파드가 뜰 때마다 약 470MB를 내려받는다.
RUN .venv/bin/python -c "from huggingface_hub import hf_hub_download as d; [d('intfloat/multilingual-e5-small', f, local_dir='/models/e5') for f in ('tokenizer.json', 'onnx/model.onnx')]"

FROM python:3.12-slim
RUN useradd --uid 10001 --create-home app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /models/e5 /models/e5
COPY app ./app
# 시연 배치 적재 API(/demo/batches)가 읽는 원본
COPY data/csv/13_powder_trace.csv ./data/csv/
COPY data/powder_trace/02_insert_851.sql data/powder_trace/03_insert_852.sql ./data/powder_trace/
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    EMBEDDING_MODEL_DIR=/models/e5
USER 10001
EXPOSE 8000
# --proxy-headers: 인그레스가 알려 주는 원래 주소(HTTPS 여부)를 믿는다.
# --timeout-graceful-shutdown: 열린 스트림이 있어도 20초 뒤에는 내려간다.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-graceful-shutdown", "20"]
