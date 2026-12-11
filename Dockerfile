FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 SYNDROMIC_DATA=/data
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY dbt ./dbt
COPY dags ./dags
RUN pip install -e .
RUN useradd --create-home svc && chown -R svc /app
USER svc
VOLUME ["/data"]
EXPOSE 8610
CMD ["syndromic", "serve", "--port", "8610"]
