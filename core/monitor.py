from __future__ import annotations

import asyncio
import platform
import re
import subprocess
import time
from typing import Iterable

from core.models import HostTarget, ProbeResult

# Compatível com saída de ping em PT-BR (Windows/Linux) e EN (Windows/Linux)
# Exemplos: "tempo=12ms", "tempo<1ms", "time=11.4 ms", "time=0,8 ms"
PING_TIME_REGEX = re.compile(r"(?:time|tempo)\s*[=<]\s*([\d.,]+)\s*ms", re.IGNORECASE)

IS_WINDOWS = platform.system().lower() == "windows"


def parse_ping_latency(output: str) -> float | None:
    """Extrai latência em milissegundos da saída textual do comando ping."""
    match = PING_TIME_REGEX.search(output)
    if not match:
        return None
    raw_value = match.group(1).replace(",", ".")
    try:
        return float(raw_value)
    except ValueError:
        return None


async def ping_host(host: str, timeout: float = 1.5) -> float | None:
    """Executa 1 ping ICMP via subprocesso do SO sem exigir privilégios elevados."""
    if IS_WINDOWS:
        timeout_ms = max(200, int(timeout * 1000))
        cmd = ["ping", "-n", "1", "-w", str(timeout_ms), host]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        timeout_s = max(1, int(round(timeout)))
        cmd = ["ping", "-c", "1", "-W", str(timeout_s), host]
        creationflags = 0

    proc: asyncio.subprocess.Process | None = None
    try:
        kwargs: dict[str, object] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.DEVNULL,
        }
        if IS_WINDOWS and creationflags:
            kwargs["creationflags"] = creationflags

        proc = await asyncio.create_subprocess_exec(*cmd, **kwargs)
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout + 0.4)

        if proc.returncode not in (0, None):
            # Ainda tentamos extrair caso algum SO retorne código diferente,
            # mas normalmente returncode != 0 significa host inacessível.
            output = stdout.decode("utf-8", errors="ignore")
            return parse_ping_latency(output)

        output = stdout.decode("utf-8", errors="ignore")
        return parse_ping_latency(output)
    except asyncio.CancelledError:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass
        raise
    except (asyncio.TimeoutError, OSError):
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass
        return None


async def check_tcp_port(
    host: str, port: int, timeout: float = 1.5
) -> tuple[bool, float | None]:
    """Verifica conectividade em uma porta TCP usando asyncio.open_connection."""
    start = time.perf_counter()
    writer: asyncio.StreamWriter | None = None
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=timeout,
        )
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return True, elapsed_ms
    except asyncio.CancelledError:
        raise
    except (asyncio.TimeoutError, OSError):
        return False, None
    finally:
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=0.3)
            except Exception:
                pass


async def probe_target(target: HostTarget, timeout: float = 1.5) -> ProbeResult:
    """Executa ping ICMP e (se configurada) checagem de porta TCP em paralelo."""
    if target.port is None:
        latency = await ping_host(target.host, timeout=timeout)
        return ProbeResult(latency_ms=latency, tcp_ok=None, tcp_latency_ms=None)

    latency, (tcp_ok, tcp_ms) = await asyncio.gather(
        ping_host(target.host, timeout=timeout),
        check_tcp_port(target.host, target.port, timeout=timeout),
    )
    return ProbeResult(latency_ms=latency, tcp_ok=tcp_ok, tcp_latency_ms=tcp_ms)


async def probe_all(
    targets: Iterable[HostTarget], timeout: float = 1.5
) -> list[tuple[HostTarget, ProbeResult]]:
    """Executa sondagens em paralelo para todos os alvos fornecidos."""
    target_list = list(targets)
    if not target_list:
        return []

    raw_results = await asyncio.gather(
        *(probe_target(target, timeout=timeout) for target in target_list),
        return_exceptions=True,
    )

    output: list[tuple[HostTarget, ProbeResult]] = []
    for target, res in zip(target_list, raw_results):
        if isinstance(res, asyncio.CancelledError):
            raise res
        if isinstance(res, Exception):
            tcp_ok = False if target.port is not None else None
            output.append((target, ProbeResult(latency_ms=None, tcp_ok=tcp_ok)))
        else:
            output.append((target, res))
    return output
