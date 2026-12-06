# -*- coding: utf-8 -*-
"""Contract tests for the data-service deployment wiring (stage 5).

These read the compose file and environment template, so they catch a
regression where the third service stops being wired the way the design
requires.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_PATH = REPO_ROOT / "docker" / "docker-compose.ghcr.yml"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"


def _compose() -> dict:
    return yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))


class TestComposeDataService:
    def test_data_service_is_a_service(self):
        services = _compose()["services"]
        assert "data-service" in services

    def test_data_service_publishes_no_host_port(self):
        """It must only be reachable on the container network."""
        service = _compose()["services"]["data-service"]
        assert "ports" not in service, "data-service must not map host ports"
        assert "expose" in service

    def test_data_service_runs_the_standalone_app(self):
        command = _compose()["services"]["data-service"]["command"]
        joined = " ".join(command) if isinstance(command, list) else str(command)
        assert "src.data_service.server:app" in joined

    def test_data_service_shares_data_volume(self):
        """The cache DB and runtime.env live under /app/data."""
        volumes = _compose()["services"]["data-service"]["volumes"]
        assert "../data:/app/data" in volumes

    def test_server_and_analyzer_depend_on_data_service(self):
        services = _compose()["services"]
        for name in ("server", "analyzer"):
            assert "data-service" in (services[name].get("depends_on") or []), (
                f"{name} must start after data-service"
            )

    def test_clients_point_at_data_service(self):
        services = _compose()["services"]
        for name in ("server", "analyzer"):
            env = services[name]["environment"]
            assert any("DATA_SERVICE_URL=http://data-service:" in item for item in env)
            assert any("DATA_SERVICE_MODE=" in item for item in env)

    def test_env_file_injection_persists(self):
        """WebUI-saved config must land on the mounted volume."""
        common_env = _compose()["x-common"]["environment"]
        assert "ENV_FILE=/app/data/runtime.env" in common_env


class TestEnvExampleDocumentsDataService:
    @pytest.fixture(scope="class")
    def text(self) -> str:
        return ENV_EXAMPLE_PATH.read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        "name",
        [
            "DATA_SERVICE_MODE",
            "DATA_SERVICE_URL",
            "DATA_SERVICE_PORT",
            "DATA_CACHE_ENABLED",
            "DATA_CACHE_DB_PATH",
            "DATA_CACHE_BUSY_TIMEOUT_MS",
            "DATA_CACHE_TTL_REALTIME_SEC",
            "DATA_CACHE_TTL_DAILY_K_SEC",
            "DATA_CACHE_TTL_CHIP_SEC",
            "DATA_CACHE_TTL_RANKING_SEC",
            "DATA_CACHE_TTL_MARKET_STATS_SEC",
            "DATA_SERVICE_MAX_CONCURRENCY_PER_SOURCE",
            "BATCH_QUOTE_ENABLED",
            "BATCH_QUOTE_SOURCES",
            "BATCH_QUOTE_MAX_PER_REQUEST",
            "BATCH_QUOTE_FALLBACK_TO_SINGLE",
            "SINA_RATE_LIMIT_MIN",
            "SINA_RATE_LIMIT_MAX",
            "TENCENT_RATE_LIMIT_MIN",
            "TENCENT_RATE_LIMIT_MAX",
            "EASTMONEY_RATE_LIMIT_MIN",
            "EASTMONEY_RATE_LIMIT_MAX",
            "TUSHARE_RATE_LIMIT_MIN",
            "TUSHARE_RATE_LIMIT_MAX",
        ],
    )
    def test_documented(self, text: str, name: str):
        assert name in text, f"{name} must be documented in .env.example"

    def test_cache_db_is_separate_from_main_db(self, text: str):
        """The cache must not default to stock_analysis.db."""
        assert "data/data_cache.db" in text
        assert "DATA_CACHE_DB_PATH" in text


class TestDataServiceServerModule:
    """Builds the real standalone app.

    ``src/data_service/server.py`` declares its own routes instead of
    importing ``api.v1.endpoints.data``, so this test does not depend on the
    full API import chain.
    """

    @pytest.fixture(scope="class")
    def server(self):
        return pytest.importorskip(
            "src.data_service.server",
            reason="standalone data-service app requires fastapi",
        )

    def test_server_exposes_app(self, server):
        assert server.app is not None
        assert server.DEFAULT_PORT == 8100

    def test_app_has_health_route(self, server):
        paths = {route.path for route in server.app.routes}
        assert "/api/health" in paths
        assert "/health" in paths

    def test_app_has_data_routes(self, server):
        paths = {route.path for route in server.app.routes}
        assert "/api/v1/data/query" in paths
        assert "/api/v1/data/batch" in paths
        assert "/api/v1/data/describe" in paths

    def test_server_does_not_import_the_broader_api(self, server):
        """The data service must stay self-contained."""
        import inspect

        source = inspect.getsource(server.create_data_service_app)
        assert "api.v1.endpoints" not in source
