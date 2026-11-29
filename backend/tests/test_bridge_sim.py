"""The price simulator is what stands in for MT5 in the deployment rehearsal: it must
speak TLS to the gateway and refuse a certificate it wasn't told to trust."""

from __future__ import annotations

import asyncio
import ssl
import subprocess
import sys
from pathlib import Path

import pytest

from app.gateway.registry import InstrumentRegistry
from app.gateway.service import GatewayConfig, GatewayService, wall_clock_ms
from app.gateway.stale import StaleMonitor
from tests.gateway_fakes import GOOD_KEY, MemoryHealth, MemorySink, MemoryTicks, instrument
from tests.test_e2e_stack import _self_signed

SIM = Path(__file__).resolve().parents[1] / "scripts" / "bridge_sim.py"


@pytest.mark.parametrize("trusted", [True, False])
async def test_simulator_streams_over_tls_only_to_a_trusted_gateway(tmp_path, trusted):
    cert = _self_signed(tmp_path)
    if cert is None:
        pytest.skip("openssl not available")
    server_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server_ctx.load_cert_chain(*cert)
    sink, health = MemorySink(), MemoryHealth()
    registry = InstrumentRegistry([instrument(1, "EURUSD", 5)])
    svc = GatewayService(GatewayConfig(), registry, sink, MemoryTicks(), health,
                         StaleMonitor(registry, sink, health, wall_clock_ms))
    server = await svc.start("127.0.0.1", 0, server_ctx)
    serving = asyncio.create_task(svc.serve(server))
    args = [sys.executable, str(SIM), "--port", str(server.sockets[0].getsockname()[1]), "--key", GOOD_KEY,
            "--tls", "--server-name", "localhost", "--rate", "200"]
    if trusted:
        args += ["--cafile", cert[0]]
    sim = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(100):
            if sink.quotes or sim.poll() is not None:
                break
            await asyncio.sleep(0.1)
        if trusted:
            assert sink.quotes, sim.poll() is not None and sim.stderr.read().decode()
        else:
            assert sim.wait(10) != 0 and not health.connects
            assert b"CERTIFICATE_VERIFY_FAILED" in sim.stderr.read()
    finally:
        sim.kill()
        sim.wait(10)
        serving.cancel()
        await asyncio.wait([serving], timeout=5)
