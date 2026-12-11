from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, DataTable, Static

from core.service_status import (
    DEFAULT_HTTP_TIMEOUT_S,
    DEFAULT_SERVICES,
    SERVICE_DEGRADED,
    SERVICE_OPERATIONAL,
    SERVICE_OUTAGE,
    SERVICE_UNKNOWN,
    ServiceCheckResult,
    ServiceTarget,
    check_all_services,
)

SERVICES_REFRESH_INTERVAL_S = 60.0


class ServiceStatusPane(Vertical):
    """Aba 3: Monitor de Status de Serviços (estilo DownDetector)."""

    def __init__(
        self,
        *,
        services: tuple[ServiceTarget, ...] = DEFAULT_SERVICES,
        refresh_interval: float = SERVICES_REFRESH_INTERVAL_S,
        timeout: float = DEFAULT_HTTP_TIMEOUT_S,
        on_status_change: Callable[[ServiceCheckResult, str], None] | None = None,
        on_log: Callable[[str, str], None] | None = None,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self.services = services
        self.refresh_interval = refresh_interval
        self.timeout = timeout
        self._on_status_change = on_status_change
        self._on_log = on_log

        self.results: dict[str, ServiceCheckResult] = {
            svc.key: ServiceCheckResult(
                service=svc,
                status=SERVICE_UNKNOWN,
                latency_ms=None,
                detail="Aguardando verificação...",
            )
            for svc in self.services
        }
        self._prev_status: dict[str, str] = {}
        self._last_checked: str = "—"
        self._loop_task: asyncio.Task[None] | None = None
        self._refresh_event = asyncio.Event()
        self._checking: bool = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="services-controls"):
            yield Static("", id="services-summary")
            yield Button(
                "↻ Atualizar Agora (u)",
                id="btn-services-refresh",
                variant="primary",
            )
        yield DataTable(id="services-table", cursor_type="row", zebra_stripes=True)
        yield Static(
            "Atualização automática a cada [bold]60s[/]  │  "
            "APIs oficiais Statuspage + checagem HTTP direta (TTFB)",
            id="services-footer-note",
        )

    def on_mount(self) -> None:
        table = self.query_one("#services-table", DataTable)
        table.border_title = "Saúde de Serviços da Internet (Mini-DownDetector)"
        table.add_column("Serviço", key="name")
        table.add_column("Tipo", key="kind")
        table.add_column("Status", key="status")
        table.add_column("Latência HTTP", key="latency")
        table.add_column("Incidente / Detalhe", key="detail")

        for svc in self.services:
            res = self.results[svc.key]
            table.add_row(
                svc.name,
                self._format_kind(svc),
                self._format_status(res.status),
                "[dim]...[/]",
                f"[dim]{res.detail}[/]",
                key=svc.key,
            )

        self._update_summary()
        self._start_loop()

    async def on_unmount(self) -> None:
        await self.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-services-refresh":
            self.trigger_refresh(manual=True)

    def _start_loop(self) -> None:
        if self._loop_task is None or self._loop_task.done():
            self._loop_task = asyncio.create_task(
                self._refresh_loop(),
                name="netpulse-services-loop",
            )

    async def stop(self) -> None:
        if self._loop_task is not None and not self._loop_task.done():
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
        self._loop_task = None

    def trigger_refresh(self, *, manual: bool = True) -> None:
        """Força atualização imediata se não houver checagem em andamento."""
        if self._checking:
            return
        if manual and self._on_log:
            self._on_log("info", "Atualização manual de status de serviços solicitada.")
        self._refresh_event.set()

    async def _refresh_loop(self) -> None:
        try:
            while True:
                await self._perform_check()
                self._refresh_event.clear()
                try:
                    await asyncio.wait_for(
                        self._refresh_event.wait(),
                        timeout=self.refresh_interval,
                    )
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            return

    async def _perform_check(self) -> None:
        if self._checking:
            return
        self._checking = True
        button = self.query_one("#btn-services-refresh", Button)
        summary = self.query_one("#services-summary", Static)
        button.disabled = True
        summary.update(
            "[bold cyan]● VERIFICANDO[/]  Consultando APIs oficiais e endpoints HTTP..."
        )

        try:
            checked = await check_all_services(self.services, timeout=self.timeout)
            self._last_checked = datetime.now().strftime("%H:%M:%S")
            table = self.query_one("#services-table", DataTable)

            for res in checked:
                key = res.service.key
                prev = self._prev_status.get(key)
                self.results[key] = res
                self._prev_status[key] = res.status

                table.update_cell(key, "status", self._format_status(res.status), update_width=True)
                table.update_cell(key, "latency", self._format_latency(res.latency_ms), update_width=True)
                table.update_cell(key, "detail", self._format_detail(res), update_width=True)

                if prev is not None and prev != res.status and self._on_status_change:
                    self._on_status_change(res, prev)

            self._update_summary()
        except asyncio.CancelledError:
            raise
        finally:
            self._checking = False
            if button.is_mounted:
                button.disabled = False

    def _update_summary(self) -> None:
        op = sum(1 for r in self.results.values() if r.status == SERVICE_OPERATIONAL)
        deg = sum(1 for r in self.results.values() if r.status == SERVICE_DEGRADED)
        out = sum(1 for r in self.results.values() if r.status == SERVICE_OUTAGE)

        self.query_one("#services-summary", Static).update(
            f"[bold green]● {op} Operacionais[/]  │  "
            f"[bold yellow]● {deg} Degradados[/]  │  "
            f"[bold red]● {out} Fora do Ar[/]  │  "
            f"[dim]Última verificação:[/] [bold]{self._last_checked}[/]"
        )

    @staticmethod
    def _format_kind(svc: ServiceTarget) -> str:
        if svc.kind == "statuspage":
            return "[cyan]API Oficial[/]"
        return "[dim]HTTP Check[/]"

    @staticmethod
    def _format_status(status: str) -> str:
        mapping = {
            SERVICE_OPERATIONAL: "[bold green]● OPERACIONAL[/]",
            SERVICE_DEGRADED: "[bold yellow]● DEGRADADO[/]",
            SERVICE_OUTAGE: "[bold red]● FORA DO AR[/]",
            SERVICE_UNKNOWN: "[dim]○ VERIFICANDO[/]",
        }
        return mapping.get(status, "[dim]○ VERIFICANDO[/]")

    @staticmethod
    def _format_latency(latency_ms: float | None) -> str:
        if latency_ms is None:
            return "[bold red]TIMEOUT[/]"
        if latency_ms > 1500.0:
            return f"[bold yellow]{latency_ms:.0f} ms[/]"
        return f"[green]{latency_ms:.0f} ms[/]"

    @staticmethod
    def _format_detail(res: ServiceCheckResult) -> str:
        if res.status == SERVICE_OUTAGE:
            return f"[red]{res.detail}[/]"
        if res.status == SERVICE_DEGRADED:
            return f"[yellow]{res.detail}[/]"
        return f"[dim]{res.detail}[/]"
