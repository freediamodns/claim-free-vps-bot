from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import bot as app
from services import DockerService, docker_service


class ClaimFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_user_cannot_claim_a_second_vps(self) -> None:
        record = {"container_name": "freevps-123"}
        with (
            patch.object(app.store, "read_locked", new=AsyncMock(return_value={"123": record})),
            patch.object(app.store, "write_locked", new=AsyncMock()),
            patch.object(app.docker_service, "get", new=AsyncMock(return_value=object())),
            patch.object(app.docker_service, "create", new=AsyncMock()) as create,
        ):
            result, name = await app.claim_vps(123, "test-user")

        self.assertEqual((result, name), ("already_claimed", "freevps-123"))
        create.assert_not_awaited()

    async def test_full_claim_pool_blocks_new_vps(self) -> None:
        claims = {"100": {"container_name": "freevps-100"}}
        with (
            patch.object(app, "MAX_ACTIVE_CLAIMS", 1),
            patch.object(app.store, "read_locked", new=AsyncMock(return_value=claims)),
            patch.object(app.store, "write_locked", new=AsyncMock()),
            patch.object(app.docker_service, "get", new=AsyncMock(return_value=object())),
            patch.object(app.docker_service, "create", new=AsyncMock()) as create,
        ):
            result, name = await app.claim_vps(200, "another-user")

        self.assertEqual((result, name), ("pool_full", None))
        create.assert_not_awaited()

    async def test_successful_claim_persists_owner_and_container(self) -> None:
        container = SimpleNamespace(name="freevps-321", id="container-id")
        claims: dict[str, dict] = {}
        with (
            patch.object(app.store, "read_locked", new=AsyncMock(return_value=claims)),
            patch.object(app.store, "write_locked", new=AsyncMock()) as write,
            patch.object(app.docker_service, "create", new=AsyncMock(return_value=container)),
        ):
            result, name = await app.claim_vps(321, "claimant")

        self.assertEqual((result, name), ("created", "freevps-321"))
        self.assertEqual(claims["321"]["owner_id"], 321)
        self.assertEqual(claims["321"]["container_id"], "container-id")
        write.assert_awaited_with(claims)


class DockerProvisioningTests(unittest.IsolatedAsyncioTestCase):
    async def test_vps_uses_fixed_limits_and_isolated_unprivileged_networking(self) -> None:
        container = object()
        client = Mock()
        client.containers.run.return_value = container
        with (
            patch.object(docker_service, "client", new=AsyncMock(return_value=client)),
            patch.object(docker_service, "ensure_image", new=AsyncMock()),
        ):
            result = await docker_service.create(123)

        self.assertIs(result, container)
        options = client.containers.run.call_args.kwargs
        self.assertEqual(options["mem_limit"], 4 * 1024**3)
        self.assertEqual(options["nano_cpus"], 2_000_000_000)
        self.assertEqual(options["network_mode"], "bridge")
        self.assertFalse(options["privileged"])
        self.assertNotIn("ports", options)
        self.assertEqual(options["pids_limit"], 512)


if __name__ == "__main__":
    unittest.main()
