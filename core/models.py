from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

HIGH_LATENCY_MS = 100.0
HIGH_LOSS_PCT = 5.0
HISTORY_SIZE = 60


@dataclass(frozen=True)
class HostTarget:
    """Representa um alvo de monitoramento (host/IP e porta TCP opcional)."""

    name: str
    host: str
    port: int | None = None

    @property
    def key(self) -> str:
        """Chave única para identificação do alvo na tabela e estatísticas."""
        return f"{self.host}:{self.port}" if self.port is not None else self.host

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "host": self.host}
        if self.port is not None:
            data["port"] = self.port
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HostTarget:
        raw_port = data.get("port")
        port: int | None = None
        if raw_port is not None and str(raw_port).strip() != "":
            port = int(raw_port)
        return cls(
            name=str(data["name"]).strip(),
            host=str(data["host"]).strip(),
            port=port,
        )


@dataclass(frozen=True)
class ProbeResult:
    """Resultado de uma coleta única (ICMP ping + checagem TCP opcional)."""

    latency_ms: float | None
    tcp_ok: bool | None = None
    tcp_latency_ms: float | None = None


@dataclass(frozen=True)
class HostEvent:
    """Evento relevante detectado na atualização de um host."""

    kind: str  # "down", "up", "spike", "tcp_down", "tcp_up"
    message: str


@dataclass
class HostStats:
    """Estatísticas em tempo real com memória constante para um HostTarget."""

    target: HostTarget
    sent: int = 0
    lost: int = 0
    last_ms: float | None = None
    min_ms: float | None = None
    max_ms: float | None = None
    sum_ms: float = 0.0
    jitter: float = 0.0
    tcp_ok: bool | None = None
    history: deque[float] = field(default_factory=lambda: deque(maxlen=HISTORY_SIZE))
    _prev_status: str = field(default="INIT", init=False, repr=False)
    _prev_tcp_ok: bool | None = field(default=None, init=False, repr=False)
    _in_spike: bool = field(default=False, init=False, repr=False)

    @property
    def received(self) -> int:
        return self.sent - self.lost

    @property
    def avg_ms(self) -> float | None:
        return (self.sum_ms / self.received) if self.received > 0 else None

    @property
    def loss_pct(self) -> float:
        return (self.lost / self.sent * 100.0) if self.sent > 0 else 0.0

    @property
    def status(self) -> str:
        if self.sent == 0:
            return "INIT"
        if self.last_ms is None:
            return "OFFLINE"
        if (
            self.last_ms > HIGH_LATENCY_MS
            or self.loss_pct > HIGH_LOSS_PCT
            or (self.target.port is not None and self.tcp_ok is False)
        ):
            return "UNSTABLE"
        return "ONLINE"

    def record(self, result: ProbeResult) -> list[HostEvent]:
        """Registra uma amostra e retorna eventos relevantes ocorridos."""
        events: list[HostEvent] = []
        prev_status = self._prev_status
        prev_tcp = self._prev_tcp_ok
        label = f"{self.target.name} ({self.target.host})"

        self.sent += 1
        self.tcp_ok = result.tcp_ok

        if result.latency_ms is None:
            self.lost += 1
            self.last_ms = None
            self.history.append(0.0)
            self._in_spike = False

            if prev_status != "OFFLINE":
                events.append(
                    HostEvent(
                        kind="down",
                        message=f"Queda/Timeout em {label}",
                    )
                )
        else:
            latency = result.latency_ms
            if self.last_ms is not None:
                diff = abs(latency - self.last_ms)
                # Média exponencial suave (EWMA) para jitter
                self.jitter = (self.jitter * 0.7) + (diff * 0.3)

            self.last_ms = latency
            self.sum_ms += latency
            self.min_ms = latency if self.min_ms is None else min(self.min_ms, latency)
            self.max_ms = latency if self.max_ms is None else max(self.max_ms, latency)
            self.history.append(latency)

            if prev_status == "OFFLINE":
                events.append(
                    HostEvent(
                        kind="up",
                        message=f"Recuperado: {label} ({latency:.1f} ms)",
                    )
                )

            if latency > HIGH_LATENCY_MS:
                if not self._in_spike:
                    events.append(
                        HostEvent(
                            kind="spike",
                            message=f"Pico de latência em {label}: {latency:.1f} ms",
                        )
                    )
                    self._in_spike = True
            else:
                self._in_spike = False

        if self.target.port is not None and result.tcp_ok is not None:
            if result.tcp_ok is False and prev_tcp is not False:
                events.append(
                    HostEvent(
                        kind="tcp_down",
                        message=f"Porta TCP {self.target.port} indisponível em {label}",
                    )
                )
            elif result.tcp_ok is True and prev_tcp is False:
                events.append(
                    HostEvent(
                        kind="tcp_up",
                        message=f"Porta TCP {self.target.port} recuperada em {label}",
                    )
                )
            self._prev_tcp_ok = result.tcp_ok

        self._prev_status = self.status
        return events

    def reset(self) -> None:
        """Zera todas as métricas mantendo o alvo configurado."""
        self.sent = 0
        self.lost = 0
        self.last_ms = None
        self.min_ms = None
        self.max_ms = None
        self.sum_ms = 0.0
        self.jitter = 0.0
        self.tcp_ok = None
        self.history.clear()
        self._prev_status = "INIT"
        self._prev_tcp_ok = None
        self._in_spike = False
