#!/bin/sh
# One container for free-tier hosting: only the UI is public, the API stays on localhost.
: "${UI_PASSWORD:?Set UI_PASSWORD for a public deployment}"
uvicorn --factory bankops.api:create_app --host 127.0.0.1 --port 8000 &
exec streamlit run ui/app.py --server.address=0.0.0.0 --server.port="${PORT:-8501}" --server.headless=true
