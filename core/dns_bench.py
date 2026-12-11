from __future__ import annotations

import asyncio
import ipaddress
import platform
import random
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

DEFAULT_DNS_DOMAINS: tuple[str, ...] = (
    "google.com",
    "github.com",
    "cloudflare.com",
    "youtube.com",
)


@dataclass(frozen=True)
class DNSServer:
    """Representa um servidor DNS para benchmark UDP/53."""

    key: str
    name: str
    ip: str
    is_system: bool = False


@dataclass
class DNSServerStats:
    """Estatísticas acumuladas de resolução DNS para um servidor."""

    server: DNSServer
    attempts: int = 0
    successes: int = 0
    last_ms: float | None = None
    min_ms: float | None = None
    max_ms: float | None = None
    sum_ms: float = 0.0

    @property
    def avg_ms(self) -> float | None:
        return (self.sum_ms / self.successes) if self.successes > 0 else None

    @property
    def success_rate(self) -> float:
        return (self.successes / self.attempts * 100.0) if self.attempts > 0 else 0.0

    def record(self, latency_ms: float | None) -> None:
        self.attempts += 1
        if latency_ms is None:
            self.last_ms = None
            return

        self.successes += 1
        self.last_ms = latency_ms
        self.sum_ms += latency_ms
        self.min_ms = latency_ms if self.min_ms is None else min(self.min_ms, latency_ms)
        self.max_ms = latency_ms if self.max_ms is None else max(self.max_ms, latency_ms)

    def reset(self) -> None:
        self.attempts = 0
        self.successes = 0
        self.last_ms = None
        self.min_ms = None
        self.max_ms = None
        self.sum_ms = 0.0


def _is_valid_ipv4(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.strip())
        return isinstance(ip, ipaddress.IPv4Address) and not ip.is_unspecified
    except ValueError:
        return False


def detect_system_dns(fallback: str = "192.168.1.1") -> str:
    """Detecta o DNS IPv4 configurado no SO (Windows Registry ou /etc/resolv.conf)."""
    system = platform.system().lower()

    if system == "windows":
        try:
            import winreg  # type: ignore[import-not-found]

            base_key = r"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_key) as interfaces:
                subkey_count = winreg.QueryInfoKey(interfaces)[0]
                for idx in range(subkey_count):
                    sub_name = winreg.EnumKey(interfaces, idx)
                    with winreg.OpenKey(interfaces, sub_name) as iface:
                        for value_name in ("NameServer", "DhcpNameServer"):
                            try:
                                raw, _ = winreg.QueryValueEx(iface, value_name)
                            except OSError:
                                continue
                            if not isinstance(raw, str):
                                continue
                            for token in raw.replace(",", " ").split():
                                if _is_valid_ipv4(token):
                                    return token
        except Exception:
            pass
    else:
        resolv = Path("/etc/resolv.conf")
        if resolv.exists():
            try:
                for line in resolv.read_text(encoding="utf-8", errors="ignore").splitlines():
                    stripped = line.strip()
                    if stripped.startswith("nameserver"):
                        parts = stripped.split()
                        if len(parts) >= 2 and _is_valid_ipv4(parts[1]):
                            return parts[1]
            except OSError:
                pass

    return fallback


def get_default_dns_servers() -> list[DNSServer]:
    """Retorna a lista padrão de servidores DNS incluindo o DNS do sistema."""
    system_dns = detect_system_dns()
    return [
        DNSServer(key="cloudflare-1", name="Cloudflare Primary", ip="1.1.1.1"),
        DNSServer(key="cloudflare-2", name="Cloudflare Secondary", ip="1.0.0.1"),
        DNSServer(key="google-1", name="Google Primary", ip="8.8.8.8"),
        DNSServer(key="google-2", name="Google Secondary", ip="8.8.4.4"),
        DNSServer(key="quad9", name="Quad9", ip="9.9.9.9"),
        DNSServer(key="opendns", name="OpenDNS", ip="208.67.222.222"),
        DNSServer(key="adguard", name="AdGuard DNS", ip="94.140.14.14"),
        DNSServer(
            key="system-dns",
            name="DNS do Sistema / Gateway",
            ip=system_dns,
            is_system=True,
        ),
    ]


def build_dns_query(domain: str, tx_id: int) -> bytes:
    """Constrói um pacote DNS RFC 1035 para consulta tipo A (IPv4) com RD=1."""
    header = struct.pack("!HHHHHH", tx_id, 0x0100, 1, 0, 0, 0)
    labels = b"".join(
        bytes([len(part)]) + part.encode("ascii")
        for part in domain.strip(".").split(".")
        if part
    )
    question = labels + b"\x00" + struct.pack("!HH", 1, 1)  # QTYPE=A, QCLASS=IN
    return header + question


def is_valid_dns_response(data: bytes, tx_id: int) -> bool:
    """Valida cabeçalho de resposta DNS (Transaction ID, QR=1, RCODE=0, ANCOUNT>=1)."""
    if len(data) < 12:
        return False
    resp_id, flags, _qdcount, ancount, _nscount, _arcount = struct.unpack(
        "!HHHHHH", data[:12]
    )
    is_response = (flags & 0x8000) != 0
    rcode = flags & 0x000F
    return resp_id == tx_id and is_response and rcode == 0 and ancount >= 1


class _DNSUDPProtocol(asyncio.DatagramProtocol):
    def __init__(self, tx_id: int, future: asyncio.Future[bytes]) -> None:
        self.tx_id = tx_id
        self.future = future

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self.future.done() and is_valid_dns_response(data, self.tx_id):
            self.future.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self.future.done():
            self.future.set_exception(exc)


async def query_dns_udp(
    server_ip: str,
    domain: str,
    *,
    port: int = 53,
    timeout: float = 2.0,
) -> float | None:
    """Mede o tempo real (ms) de uma consulta DNS tipo A via UDP/53."""
    loop = asyncio.get_running_loop()
    tx_id = random.randint(1, 65535)
    packet = build_dns_query(domain, tx_id)
    future: asyncio.Future[bytes] = loop.create_future()
    transport: asyncio.DatagramTransport | None = None

    try:
        transport, _ = await asyncio.wait_for(
            loop.create_datagram_endpoint(
                lambda: _DNSUDPProtocol(tx_id, future),
                remote_addr=(server_ip, port),
            ),
            timeout=timeout,
        )
        start = time.perf_counter()
        transport.sendto(packet)
        await asyncio.wait_for(future, timeout=timeout)
        return (time.perf_counter() - start) * 1000.0
    except asyncio.CancelledError:
        raise
    except (asyncio.TimeoutError, OSError):
        return None
    finally:
        if transport is not None:
            transport.close()


async def benchmark_dns_round(
    servers: Iterable[DNSServer],
    domain: str,
    *,
    timeout: float = 2.0,
) -> list[tuple[DNSServer, float | None]]:
    """Executa uma rodada de consultas DNS em paralelo para todos os servidores."""
    server_list = list(servers)
    if not server_list:
        return []

    raw = await asyncio.gather(
        *(query_dns_udp(srv.ip, domain, timeout=timeout) for srv in server_list),
        return_exceptions=True,
    )
    results: list[tuple[DNSServer, float | None]] = []
    for srv, res in zip(server_list, raw):
        if isinstance(res, asyncio.CancelledError):
            raise res
        if isinstance(res, Exception):
            results.append((srv, None))
        else:
            results.append((srv, res))
    return results
