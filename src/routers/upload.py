"""
src/routers/upload.py
--------------------------------------------------------------------------------
File upload router for damaged product photographic evidence.
--------------------------------------------------------------------------------
"""

import os
import uuid
from pathlib import Path
from fastapi import APIRouter, Depends, UploadFile, File, HTTPException, status
from pydantic import BaseModel
from src.auth import SessionUser, require_authenticated

router = APIRouter(prefix="/api/upload", tags=["Uploads"])

UPLOAD_DIR = Path(__file__).resolve().parent.parent.parent / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


class UploadResponse(BaseModel):
    filename: str
    file_url: str
    content_type: str


@router.post("", response_model=UploadResponse)
async def upload_proof(
    file: UploadFile = File(...),
    _user: SessionUser = Depends(require_authenticated),
):
    """
    Receives customer photo evidence for damaged goods claims.
    Saves the file to local uploads directory and returns the public asset URL.
    """
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file format '{ext}'. Allowed image formats: {', '.join(ALLOWED_EXTENSIONS)}"
        )

    # Sanitize and create unique file path
    safe_name = f"{uuid.uuid4().hex[:8]}_{Path(file.filename).name}"
    target_path = UPLOAD_DIR / safe_name

    try:
        content = await file.read()
        target_path.write_bytes(content)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to save uploaded file: {str(e)}"
        )

    return UploadResponse(
        filename=file.filename,
        file_url=f"/uploads/{safe_name}",
        content_type=file.content_type or "image/jpeg"
    )

