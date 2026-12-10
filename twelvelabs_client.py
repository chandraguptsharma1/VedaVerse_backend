"""Async TwelveLabs v1.3 REST client for RellyBee Creative Studio (video indexing, search & timestamp analysis)."""

from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from config import get_settings

logger = logging.getLogger("virtual_ai_office.twelvelabs")

TL_BASE = "https://api.twelvelabs.io/v1.3"


class TwelveLabsClient:
    def _headers(self) -> Optional[dict[str, str]]:
        key = (get_settings().TWELVELABS_API_KEY or "").strip()
        if not key:
            return None
        return {"x-api-key": key}

    def is_configured(self) -> bool:
        return self._headers() is not None

    async def get_status(self) -> dict[str, Any]:
        headers = self._headers()
        if not headers:
            return {"configured": False, "indexes": [], "message": "Set TWELVELABS_API_KEY in backend/.env"}

        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                r = await client.get(f"{TL_BASE}/indexes", headers=headers)
                if r.status_code == 200:
                    data = r.json()
                    return {
                        "configured": True,
                        "status": "connected",
                        "indexes": data.get("data", []),
                    }
                return {"configured": True, "status": "error", "code": r.status_code, "detail": r.text[:250]}
        except Exception as exc:
            return {"configured": True, "status": "unreachable", "detail": repr(exc)}

    async def ensure_index(self, index_name: str = "rellybee-studio") -> Optional[str]:
        cfg = get_settings()
        if (cfg.TWELVELABS_INDEX_ID or "").strip():
            return cfg.TWELVELABS_INDEX_ID.strip()

        headers = self._headers()
        if not headers:
            return None

        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{TL_BASE}/indexes", headers=headers)
            if r.status_code == 200:
                for idx in r.json().get("data", []):
                    if idx.get("index_name") == index_name:
                        return idx.get("_id")
                if r.json().get("data"):
                    return r.json()["data"][0].get("_id")

            # Create a new Marengo + Pegasus index on free tier
            create_r = await client.post(
                f"{TL_BASE}/indexes",
                headers=headers,
                json={
                    "index_name": index_name,
                    "models": [
                        {"model_name": "marengo2.7", "model_options": ["visual", "audio"]},
                        {"model_name": "pegasus1.2", "model_options": ["visual", "audio"]},
                    ],
                },
            )
            if 200 <= create_r.status_code < 300:
                return create_r.json().get("_id")
            logger.warning("TwelveLabs ensure_index failed (%s): %s", create_r.status_code, create_r.text[:200])
        return None

    async def index_video_url(self, video_url: str, index_id: Optional[str] = None) -> dict[str, Any]:
        headers = self._headers()
        if not headers:
            return {"status": "not_configured", "message": "TWELVELABS_API_KEY not set"}

        idx_id = index_id or await self.ensure_index()
        if not idx_id:
            return {"status": "error", "message": "Could not create or find TwelveLabs index"}

        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{TL_BASE}/tasks",
                headers=headers,
                data={"index_id": idx_id, "video_url": video_url},
            )
            if 200 <= resp.status_code < 300:
                return {"status": "queued", "index_id": idx_id, **resp.json()}
            return {"status": "error", "code": resp.status_code, "detail": resp.text[:300]}

    async def analyze_video(self, video_id: str, prompt: Optional[str] = None) -> dict[str, Any]:
        headers = self._headers()
        if not headers:
            return {"status": "not_configured", "message": "TWELVELABS_API_KEY not set"}

        ask = prompt or (
            "List 3 viral YouTube Shorts moments with exact start/end timestamps, "
            "2 Long-Video breakdown angles, and 1 high-CTR thumbnail moment."
        )
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                f"{TL_BASE}/generate",
                headers=headers,
                json={"video_id": video_id, "prompt": ask, "temperature": 0.3},
            )
            if 200 <= resp.status_code < 300:
                return {"status": "ok", **resp.json()}
            return {"status": "error", "code": resp.status_code, "detail": resp.text[:300]}


twelvelabs_client = TwelveLabsClient()
