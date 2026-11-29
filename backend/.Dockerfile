# One image for every backend process; the Compose file picks the command.
FROM python:3.12-slim AS build
WORKDIR /src
COPY requirements.lock pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir --prefix=/install -c requirements.lock .

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 KT5_HEARTBEAT_DIR=/tmp/kt5
RUN useradd --system --uid 10001 --no-create-home kt5
COPY --from=build /install /usr/local
# Run from the source tree so `app` and the migrations are the same files.
WORKDIR /srv/kt5
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
USER kt5
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--ws-max-size", "65536"]
