FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    ANCHOR_DB_PATH=/tmp/anchor_resin_query/lexicon.sqlite \
    ANCHOR_POLICY_PATH=/app/configs/anchor_policy.json \
    ANCHOR_SEED_PATH=/app/configs/mortar_seed.json

COPY pyproject.toml requirements.txt ./
COPY src ./src
COPY configs ./configs
COPY sample_data ./sample_data
COPY docs ./docs
COPY tests ./tests

RUN mkdir -p /tmp/anchor_resin_query

EXPOSE 8000

CMD ["python3", "-m", "anchor_resin_query.server", "--host", "0.0.0.0", "--port", "8000"]
