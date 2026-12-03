install:
	pip install -r requirements-dev.txt
data:
	python scripts/make_scenarios.py
api:
	uvicorn --factory bankops.api:create_app --reload
ui:
	streamlit run ui/app.py
test:
	ruff check . && pytest --cov=bankops --cov-report=term-missing
eval:
	python -m scripts.evaluate
