FROM python:3.11-slim AS app

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONPATH=/app/london_housing

EXPOSE 8501

CMD ["streamlit", "run", "london_housing/app/streamlit.py", \
     "--server.port=8501", \
     "--server.address=0.0.0.0", \
     "--server.headless=true"]

FROM app AS pipeline
RUN pip install --no-cache-dir -r requirements-orchestration.txt
RUN mkdir -p /var/dagster && cp docker/dagster/dagster.yaml /var/dagster/dagster.yaml
ENV DAGSTER_HOME=/var/dagster
