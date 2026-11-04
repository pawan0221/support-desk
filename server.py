"""
server.py
--------------------------------------------------------------------------------
Entry point to run the FastAPI backend server using Uvicorn.

Usage:
    python server.py
    # Or directly with uvicorn:
    uvicorn src.api:app --reload --port 8000
--------------------------------------------------------------------------------
"""

import uvicorn

if __name__ == "__main__":
    print("[INFO] Starting AI SupportDesk Multi-Agent API server on http://localhost:8000")
    print("[INFO] Swagger API Docs available at http://localhost:8000/docs")
    uvicorn.run("src.api:app", host="127.0.0.1", port=8000, reload=True)

