.PHONY: install api web dashboard test lint eval demo snapshot

install:
	pip install -e '.[dev,dashboard]' && cd frontend && npm install

api:
	uvicorn urbanrelay.api:app --reload --port 8000

web:
	cd frontend && npm run dev

dashboard:
	streamlit run dashboard/app.py

test:
	pytest -q && cd frontend && npm test

lint:
	ruff check . && ruff format --check .

snapshot:
	python scripts/fetch_snapshot.py

eval:
	urbanrelay-eval --out reports

demo:
	python scripts/build_demo.py
