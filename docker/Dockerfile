FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 CREWAI_DISABLE_TELEMETRY=true CREWAI_TRACING_ENABLED=false HOME=/tmp
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bankops bankops
COPY ui ui
COPY .streamlit .streamlit
COPY data data
COPY start_hosted.sh .
RUN mkdir /state && chown 10001 /state
USER 10001
EXPOSE 8000 8501
CMD ["sh", "-c", "uvicorn --factory bankops.api:create_app --host 0.0.0.0 --port ${PORT:-8000}"]
