Install: `python -m pip install -r requirements.txt` (Python 3.11+)
Create a key: `python create_key.py northbridge asha write`
Run: `uvicorn app.main:app`, then open http://127.0.0.1:8000/docs (send the key as `x-api-key`)
Test: `pytest`
