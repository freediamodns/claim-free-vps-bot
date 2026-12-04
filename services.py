from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

import docker
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
CLAIMS_FILE = ROOT / "data" / "claims.json"
LOG = logging.getLogger("freevps")
load_dotenv(ROOT / ".env")


def positive_int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        result = int(value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a positive whole number.") from exc
    if result < 1:
        raise RuntimeError(f"{name} must be a positive whole number.")
    return result


MAX_ACTIVE_CLAIMS = positive_int_env("MAX_ACTIVE_CLAIMS", 20)
FREEVM_GUILD_ID = positive_int_env("FREEVM_GUILD_ID", 1559218178754879640)


class ClaimStore:
    """Atomic local storage for one VPS claim per Discord account."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()

    @staticmethod
    def _read() -> dict[str, dict[str, Any]]:
        try:
            with CLAIMS_FILE.open("r", encoding="utf-8") as handle:
                claims = json.load(handle)
        except FileNotFoundError:
            return {}
        except json.JSONDecodeError as exc:
            raise RuntimeError("The claims data file contains invalid JSON.") from exc
        if not isinstance(claims, dict) or not all(
            isinstance(key, str) and isinstance(value, dict)
            for key, value in claims.items()
        ):
            raise RuntimeError("The claims data file has an invalid structure.")
        return claims

    @staticmethod
    def _write(claims: dict[str, dict[str, Any]]) -> None:
        CLAIMS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = CLAIMS_FILE.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(claims, handle, indent=2)
        temporary.replace(CLAIMS_FILE)

    async def read_locked(self) -> dict[str, dict[str, Any]]:
        return await asyncio.to_thread(self._read)

    async def write_locked(self, claims: dict[str, dict[str, Any]]) -> None:
        await asyncio.to_thread(self._write, claims)


class DockerService:
    IMAGE = "free-vps-ubuntu:24.04-v1"
    RAM_BYTES = 4 * 1024**3
    NANO_CPUS = 2_000_000_000

    def __init__(self) -> None:
        self._client: docker.DockerClient | None = None
        self._client_lock = asyncio.Lock()
        self._image_lock = asyncio.Lock()

    async def client(self) -> docker.DockerClient:
        async with self._client_lock:
            if self._client is None:
                base_url = os.getenv("DOCKER_BASE_URL")
                if base_url:
                    self._client = await asyncio.to_thread(
                        docker.DockerClient, base_url=base_url, timeout=60
                    )
                else:
                    self._client = await asyncio.to_thread(docker.from_env, timeout=60)
                await asyncio.to_thread(self._client.ping)
            return self._client

    @staticmethod
    def _build_image(client: docker.DockerClient) -> None:
        _, events = client.images.build(
            path=str(ROOT / "container"),
            dockerfile="Dockerfile",
            tag=DockerService.IMAGE,
            rm=True,
        )
        for event in events:
            if event.get("error"):
                raise DockerException(event["error"])

    async def ensure_image(self, client: docker.DockerClient) -> None:
        async with self._image_lock:
            try:
                image = await asyncio.to_thread(client.images.get, self.IMAGE)
            except ImageNotFound:
                image = None
            if image is None:
                await asyncio.to_thread(self._build_image, client)

    async def get(self, name_or_id: str):
        client = await self.client()
        return await asyncio.to_thread(client.containers.get, name_or_id)

    async def create(self, user_id: int):
        client = await self.client()
        await self.ensure_image(client)
        name = f"freevps-{user_id}"
        try:
            return await asyncio.to_thread(
                client.containers.run,
                self.IMAGE,
                name=name,
                hostname=name,
                command=["sleep", "infinity"],
                detach=True,
                restart_policy={"Name": "unless-stopped"},
                network_mode="bridge",
                privileged=False,
                mem_limit=self.RAM_BYTES,
                nano_cpus=self.NANO_CPUS,
                pids_limit=512,
                security_opt=["no-new-privileges:true"],
                labels={
                    "freevps.managed": "true",
                    "freevps.owner_id": str(user_id),
                },
            )
        except APIError as exc:
            if getattr(exc.response, "status_code", None) != 409:
                raise
            try:
                existing = await asyncio.to_thread(client.containers.get, name)
            except NotFound:
                raise exc
            labels = existing.labels or {}
            if (
                labels.get("freevps.managed") != "true"
                or labels.get("freevps.owner_id") != str(user_id)
            ):
                raise exc
            raise RuntimeError(
                "A VPS container already exists for this account but has no saved claim record. "
                "Contact the bot operator to recover it."
            ) from exc

    async def remove(self, container: Any) -> None:
        await asyncio.to_thread(container.remove, force=True)

    async def exec(self, container: Any, command: str, *, detach: bool = False):
        return await asyncio.to_thread(
            container.exec_run,
            ["sh", "-c", command],
            detach=detach,
        )


store = ClaimStore()
docker_service = DockerService()
