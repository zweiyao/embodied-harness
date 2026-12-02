# Copyright (c) 2026 uni-robot-agent contributors (MIT License).
# Adapted for RPent unified Codex provider gateway.

"""Project embedded provider images into content-addressed local artifacts."""

from __future__ import annotations

import base64
import binascii
import hashlib
from pathlib import Path
from typing import Any

IMAGE_REF_KEY = "$rpent_provider_image"


class LocalImageStore:
    """Content-addressed store for images extracted from provider wire payloads."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def put_bytes(self, data: bytes, media_type: str) -> dict[str, str]:
        ext = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/webp": ".webp",
        }.get(media_type.lower(), ".bin")
        digest = hashlib.sha256(data).hexdigest()
        rel = f"images/{digest}{ext}"
        target = self.root / f"{digest}{ext}"
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(target)
        return {"artifact_id": rel}

    def local_path(self, artifact_id: str) -> Path:
        path = self.root.parent / artifact_id
        if not path.is_file():
            raise FileNotFoundError(f"Missing stored image: {path}")
        return path

    @staticmethod
    def relative_path(artifact_id: str) -> str:
        return artifact_id


def externalize_images(value: Any, artifacts: Any | None) -> Any:
    """Preserve wire structure and exact image bytes without duplicating blobs."""
    if artifacts is None:
        return value
    if isinstance(value, dict):
        mime = (
            value.get("mime_type") or value.get("mimeType") or value.get("media_type")
        )
        if (
            isinstance(mime, str)
            and mime.startswith("image/")
            and isinstance(value.get("data"), str)
        ):
            return {
                **{
                    key: externalize_images(item, artifacts)
                    for key, item in value.items()
                    if key != "data"
                },
                "image_url": _image_reference(mime, value["data"], artifacts),
            }
        return {key: externalize_images(item, artifacts) for key, item in value.items()}
    if isinstance(value, list):
        return [externalize_images(item, artifacts) for item in value]
    if isinstance(value, str) and value.startswith("data:image/") and "," in value:
        header, encoded = value[5:].split(",", 1)
        if header.endswith(";base64"):
            return _image_reference(header.removesuffix(";base64"), encoded, artifacts)
    return value


def _image_reference(media_type: str, encoded: str, artifacts: Any) -> dict[str, Any]:
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("provider image contains invalid base64") from error
    ref = artifacts.put_bytes(data, media_type)
    artifacts.local_path(ref["artifact_id"])
    return {
        IMAGE_REF_KEY: artifacts.relative_path(ref["artifact_id"]),
        "media_type": media_type,
        "size": len(data),
    }
