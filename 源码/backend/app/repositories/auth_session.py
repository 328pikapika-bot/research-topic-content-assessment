"""Shared session revocations; store token hashes, never browser cookies."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from pymongo import MongoClient
from pymongo.errors import PyMongoError

from app.core.config import MONGO_DB, MONGO_URI


class AuthSessionStorageError(RuntimeError):
    """The session revocation store is unavailable."""


class InMemorySessionRevocations:
    """Process-local store for isolated unit tests and local memory mode."""

    def __init__(self) -> None:
        self._revocations: dict[str, float] = {}
        self._lock = threading.Lock()

    async def is_revoked(self, token_hash: str) -> bool:
        with self._lock:
            expiry = self._revocations.get(token_hash, 0)
            if expiry <= time.time():
                self._revocations.pop(token_hash, None)
                return False
            return True

    async def revoke(self, token_hash: str, ttl_seconds: int) -> None:
        with self._lock:
            now = time.time()
            self._revocations = {key: exp for key, exp in self._revocations.items() if exp > now}
            self._revocations[token_hash] = now + ttl_seconds


class MongoSessionRevocations:
    """Persistent revocations work across restarts and backend workers."""

    def __init__(self) -> None:
        self._collection = None
        self._client = None
        self._lock = threading.Lock()

    def _get_collection(self):
        with self._lock:
            if self._collection is None:
                self._client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
                collection = self._client[MONGO_DB]["content_assessment_session_revocations"]
                collection.create_index("expires_at", expireAfterSeconds=0)
                self._collection = collection
            return self._collection

    async def is_revoked(self, token_hash: str) -> bool:
        def read() -> bool:
            collection = self._get_collection()
            return collection.find_one({"_id": token_hash}, {"_id": 1}) is not None

        try:
            return await asyncio.to_thread(read)
        except PyMongoError as exc:
            raise AuthSessionStorageError("Session verification is temporarily unavailable") from exc

    async def revoke(self, token_hash: str, ttl_seconds: int) -> None:
        def write() -> None:
            collection = self._get_collection()
            collection.update_one(
                {"_id": token_hash},
                {"$set": {"expires_at": datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)}},
                upsert=True,
            )

        try:
            await asyncio.to_thread(write)
        except PyMongoError as exc:
            raise AuthSessionStorageError("Session revocation is temporarily unavailable") from exc


@lru_cache(maxsize=1)
def get_session_revocations() -> InMemorySessionRevocations | MongoSessionRevocations:
    if os.getenv("USE_MEMORY_STORE", "").strip().lower() in {"true", "1", "yes", "on"}:
        return InMemorySessionRevocations()
    return MongoSessionRevocations()
