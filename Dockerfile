FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
COPY dbt ./dbt
COPY workspace.yaml ./

RUN pip install --no-cache-dir -e ".[transform,orchestration]"

ENV DAGSTER_HOME=/srv/mlb/dagster_home
