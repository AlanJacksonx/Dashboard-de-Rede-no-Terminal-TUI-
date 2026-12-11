from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Iterable, Literal

import httpx

SERVICE_OPERATIONAL = "OPERATIONAL"
SERVICE_DEGRADED = "DEGRADED"
SERVICE_OUTAGE = "OUTAGE"
SERVICE_UNKNOWN = "UNKNOWN"

HTTP_DEGRADED_THRESHOLD_MS = 1500.0
DEFAULT_HTTP_TIMEOUT_S = 3.0


@dataclass(frozen=True)
class ServiceTarget:
    """Definição de um serviço monitorado (API Statuspage ou checagem HTTP direta)."""

    key: str
    name: str
    kind: Literal["statuspage", "http"]
    url: str
    degraded_ms: float = HTTP_DEGRADED_THRESHOLD_MS


@dataclass(frozen=True)
class ServiceCheckResult:
    """Resultado de uma verificação de saúde de serviço."""

    service: ServiceTarget
    status: str
    latency_ms: float | None
    detail: str
    http_code: int | None = None


DEFAULT_SERVICES: tuple[ServiceTarget, ...] = (
    # APIs Oficiais Statuspage
    ServiceTarget(
        key="github",
        name="GitHub",
        kind="statuspage",
        url="https://www.githubstatus.com/api/v2/status.json",
    ),
    ServiceTarget(
        key="cloudflare",
        name="Cloudflare",
        kind="statuspage",
        url="https://www.cloudflarestatus.com/api/v2/status.json",
    ),
    ServiceTarget(
        key="discord",
        name="Discord",
        kind="statuspage",
        url="https://discordstatus.com/api/v2/status.json",
    ),
    ServiceTarget(
        key="openai",
        name="OpenAI",
        kind="statuspage",
        url="https://status.openai.com/api/v2/status.json",
    ),
    ServiceTarget(
        key="vercel",
        name="Vercel",
        kind="statuspage",
        url="https://www.vercel-status.com/api/v2/status.json",
    ),
    ServiceTarget(
        key="reddit",
        name="Reddit",
        kind="statuspage",
        url="https://www.redditstatus.com/api/v2/status.json",
    ),
    ServiceTarget(
        key="twitch",
        name="Twitch",
        kind="statuspage",
        url="https://status.twitch.com/api/v2/status.json",
    ),
    # Checagem HTTP/HTTPS Direta
    ServiceTarget(
        key="google",
        name="Google",
        kind="http",
        url="https://www.google.com",
    ),
    ServiceTarget(
        key="youtube",
        name="YouTube",
        kind="http",
        url="https://www.youtube.com",
    ),
    ServiceTarget(
        key="whatsapp",
        name="WhatsApp Web",
        kind="http",
        url="https://web.whatsapp.com",
    ),
    ServiceTarget(
        key="steam",
        name="Steam",
        kind="http",
        url="https://store.steampowered.com",
    ),
    ServiceTarget(
        key="instagram",
        name="Instagram",
        kind="http",
        url="https://www.instagram.com",
    ),
)


def parse_statuspage_payload(payload: dict[str, object]) -> tuple[str, str]:
    """Interpreta resposta JSON padrão Statuspage (/api/v2/status.json)."""
    status_obj = payload.get("status")
    if not isinstance(status_obj, dict):
        return SERVICE_DEGRADED, "Resposta da API fora do padrão"

    indicator = str(status_obj.get("indicator", "")).strip().lower()
    description = str(status_obj.get("description", "")).strip()

    if indicator == "none":
        return SERVICE_OPERATIONAL, description or "Todos os sistemas operacionais"
    if indicator in ("minor", "maintenance"):
        return SERVICE_DEGRADED, description or "Instabilidade parcial / manutenção"
    if indicator in ("major", "critical"):
        return SERVICE_OUTAGE, description or "Incidente crítico ativo"

    return SERVICE_DEGRADED, description or f"Status desconhecido ({indicator or 'n/a'})"


async def _check_statuspage(
    client: httpx.AsyncClient, service: ServiceTarget
) -> ServiceCheckResult:
    start = time.perf_counter()
    try:
        response = await client.get(service.url)
        latency_ms = (time.perf_counter() - start) * 1000.0

        if response.status_code >= 500:
            return ServiceCheckResult(
                service=service,
                status=SERVICE_OUTAGE,
                latency_ms=latency_ms,
                detail=f"API retornou HTTP {response.status_code}",
                http_code=response.status_code,
            )

        data = response.json()
        if not isinstance(data, dict):
            return ServiceCheckResult(
                service=service,
                status=SERVICE_DEGRADED,
                latency_ms=latency_ms,
                detail="Formato JSON inesperado",
                http_code=response.status_code,
            )

        status, detail = parse_statuspage_payload(data)
        return ServiceCheckResult(
            service=service,
            status=status,
            latency_ms=latency_ms,
            detail=detail,
            http_code=response.status_code,
        )
    except asyncio.CancelledError:
        raise
    except httpx.TimeoutException:
        return ServiceCheckResult(
            service=service,
            status=SERVICE_OUTAGE,
            latency_ms=None,
            detail="Timeout ao consultar API (> 3s)",
        )
    except (httpx.HTTPError, ValueError):
        return ServiceCheckResult(
            service=service,
            status=SERVICE_OUTAGE,
            latency_ms=None,
            detail="Falha de conexão / API inacessível",
        )


async def _check_http_direct(
    client: httpx.AsyncClient, service: ServiceTarget
) -> ServiceCheckResult:
    start = time.perf_counter()
    try:
        # stream("GET") mede o TTFB real sem baixar o corpo inteiro da página
        async with client.stream("GET", service.url) as response:
            latency_ms = (time.perf_counter() - start) * 1000.0
            code = response.status_code

        if code >= 500:
            return ServiceCheckResult(
                service=service,
                status=SERVICE_OUTAGE,
                latency_ms=latency_ms,
                detail=f"Erro de servidor (HTTP {code})",
                http_code=code,
            )

        if latency_ms > service.degraded_ms:
            return ServiceCheckResult(
                service=service,
                status=SERVICE_DEGRADED,
                latency_ms=latency_ms,
                detail=f"HTTP {code} — resposta lenta (> {int(service.degraded_ms)} ms)",
                http_code=code,
            )

        return ServiceCheckResult(
            service=service,
            status=SERVICE_OPERATIONAL,
            latency_ms=latency_ms,
            detail=f"HTTP {code} OK",
            http_code=code,
        )
    except asyncio.CancelledError:
        raise
    except httpx.TimeoutException:
        return ServiceCheckResult(
            service=service,
            status=SERVICE_OUTAGE,
            latency_ms=None,
            detail="Timeout HTTP (> 3s)",
        )
    except httpx.HTTPError:
        return ServiceCheckResult(
            service=service,
            status=SERVICE_OUTAGE,
            latency_ms=None,
            detail="Serviço inacessível / erro de rede",
        )


async def check_service(
    client: httpx.AsyncClient, service: ServiceTarget
) -> ServiceCheckResult:
    if service.kind == "statuspage":
        return await _check_statuspage(client, service)
    return await _check_http_direct(client, service)


async def check_all_services(
    services: Iterable[ServiceTarget] = DEFAULT_SERVICES,
    *,
    timeout: float = DEFAULT_HTTP_TIMEOUT_S,
) -> list[ServiceCheckResult]:
    """Verifica todos os serviços em paralelo com timeouts curtos e seguros."""
    service_list = list(services)
    if not service_list:
        return []

    headers = {
        "User-Agent": "NetPulse-TUI/2.0 (+https://github.com)",
        "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
    }

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout),
        follow_redirects=True,
        headers=headers,
    ) as client:
        raw = await asyncio.gather(
            *(check_service(client, svc) for svc in service_list),
            return_exceptions=True,
        )

    results: list[ServiceCheckResult] = []
    for svc, res in zip(service_list, raw):
        if isinstance(res, asyncio.CancelledError):
            raise res
        if isinstance(res, Exception):
            results.append(
                ServiceCheckResult(
                    service=svc,
                    status=SERVICE_OUTAGE,
                    latency_ms=None,
                    detail="Erro inesperado na verificação",
                )
            )
        else:
            results.append(res)
    return results
