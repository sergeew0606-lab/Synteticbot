import asyncio
from datetime import datetime, timezone

import httpx

import config


class Database:
    def __init__(self) -> None:
        if not config.FIREBASE_DB_URL or not config.FIREBASE_AUTH_SECRET:
            raise RuntimeError("FIREBASE_DB_URL и FIREBASE_AUTH_SECRET не заданы в .env")
        self._root = config.FIREBASE_DB_URL.rstrip("/")
        self._base = self._root + "/users"
        self._secret = config.FIREBASE_AUTH_SECRET

    def _url(self, path: str = "") -> str:
        return f"{self._base}{path}.json?auth={self._secret}"

    def _keys_url(self, path: str = "") -> str:
        return f"{self._root}/keys{path}.json?auth={self._secret}"

    def _loader_url(self, beta: bool = False) -> str:
        name = "loader_beta" if beta else "loader"
        return f"{self._root}/{name}.json?auth={self._secret}"

    def _payments_url(self, path: str = "") -> str:
        return f"{self._root}/payments{path}.json?auth={self._secret}"

    async def list_payments(self) -> dict:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.get(self._payments_url())
            resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def get_payment(self, payment_id: str) -> dict | None:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(self._payments_url(f"/{payment_id}"))
            resp.raise_for_status()
        return resp.json()

    async def save_payment(self, payment_id: str, payload: dict) -> None:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.put(self._payments_url(f"/{payment_id}"), json=payload)
            resp.raise_for_status()

    async def patch_payment(self, payment_id: str, patch: dict) -> None:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.patch(self._payments_url(f"/{payment_id}"), json=patch)
            resp.raise_for_status()

    async def get_loader(self, beta: bool = False) -> dict | None:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(self._loader_url(beta))
            resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else None

    async def set_loader(self, payload: dict, beta: bool = False) -> None:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.put(self._loader_url(beta), json=payload)
            resp.raise_for_status()

    async def get_user(self, user_id: int) -> dict | None:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(self._url(f"/{user_id}"))
            resp.raise_for_status()
        return resp.json()

    async def create_user(
        self,
        user_id: int,
        nickname: str,
        password: str,
        uid: int,
        username: str | None = None,
        first_name: str | None = None,
    ) -> dict:
        payload = {
            "user_id": user_id,
            "nickname": nickname,
            "password": password,
            "uid": uid,
            "username": username,
            "first_name": first_name,
            "registered_at": datetime.now(timezone.utc).isoformat(),
            "logged_in": True,
            "login_at": datetime.now(timezone.utc).isoformat(),
            "blocked": False,
        }
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.put(self._url(f"/{user_id}"), json=payload)
            resp.raise_for_status()
        return resp.json()

    async def patch_user(self, user_id: int, patch: dict) -> dict | None:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.patch(self._url(f"/{user_id}"), json=patch)
            resp.raise_for_status()
        return resp.json()

    async def list_users(self) -> dict:
        async with httpx.AsyncClient(timeout=20) as client:
            last_exc = None
            for attempt in range(3):
                try:
                    resp = await client.get(self._url())
                    resp.raise_for_status()
                    data = resp.json()
                    break
                except Exception as exc:
                    last_exc = exc
                    await asyncio.sleep(1.5)
            else:
                raise last_exc
        if not isinstance(data, dict):
            return {}
        return {
            raw_id: u
            for raw_id, u in data.items()
            if isinstance(u, dict)
            and str(raw_id).lstrip("-").isdigit()
            and u.get("nickname")
        }

    async def ensure_user_id(self, user_id: int) -> None:
        await self.patch_user(user_id, {"user_id": user_id})

    async def set_hwid(self, user_id: int, hwid: str) -> None:
        await self.patch_user(user_id, {"hwid": hwid})

    async def find_by_nickname(self, nickname: str) -> dict | None:
        users = await self.list_users()
        for u in users.values():
            if isinstance(u, dict) and (u.get("nickname") or "").lower() == nickname.lower():
                return u
        return None

    async def find_user_id(self, nickname: str) -> int | None:
        users = await self.list_users()
        for raw_id, u in users.items():
            if isinstance(u, dict) and (u.get("nickname") or "").lower() == nickname.lower():
                try:
                    return int(raw_id)
                except Exception:
                    return None
        return None

    async def count_users(self) -> int:
        return len(await self.list_users())

    async def list_keys(self) -> dict:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(self._keys_url())
            resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def get_key(self, key: str) -> dict | None:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(self._keys_url(f"/{key}"))
            resp.raise_for_status()
        return resp.json()

    async def save_key(self, key: str, payload: dict) -> None:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.put(self._keys_url(f"/{key}"), json=payload)
            resp.raise_for_status()

    async def consume_key(self, key: str, user_id: int) -> None:
        await self._patch_key(key, {"used_by": user_id, "used_at": datetime.now(timezone.utc).isoformat()})

    async def _patch_key(self, key: str, patch: dict) -> None:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.patch(self._keys_url(f"/{key}"), json=patch)
            resp.raise_for_status()
