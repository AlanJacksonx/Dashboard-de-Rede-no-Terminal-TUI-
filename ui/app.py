from __future__ import annotations

import asyncio
import time
from datetime import datetime

from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.widgets import (
    DataTable,
    Footer,
    Header,
    RichLog,
    Sparkline,
    Static,
    TabbedContent,
    TabPane,
)

from core.models import HostEvent, HostStats, HostTarget
from core.monitor import probe_all
from core.service_status import (
    SERVICE_DEGRADED,
    SERVICE_OPERATIONAL,
    SERVICE_OUTAGE,
    ServiceCheckResult,
)
from core.storage import ProfileStore
from ui.modals import AddHostModal, ConfirmDeleteModal, ProfileSelectModal
from ui.tabs.dns_tab import BENCHMARK_ROUNDS, DNSBenchmarkPane
from ui.tabs.services_tab import SERVICES_REFRESH_INTERVAL_S, ServiceStatusPane

POLL_INTERVAL_S = 1.5
PROBE_TIMEOUT_S = 1.5

TAB_MONITOR = "tab-monitor"
TAB_DNS = "tab-dns"
TAB_SERVICES = "tab-services"


class NetPulseApp(App[None]):
    """Dashboard de Monitoramento de Rede no Terminal (NetPulse TUI v2.0)."""

    TITLE = "NetPulse TUI v2.0"
    SUB_TITLE = "Monitoramento de Rede, DNS & Serviços"
    CSS_PATH = "styles.tcss"

    BINDINGS = [
        ("1", "switch_tab('tab-monitor')", "1:Monitor"),
        ("2", "switch_tab('tab-dns')", "2:DNS"),
        ("3", "switch_tab('tab-services')", "3:Serviços"),
        ("a", "add_host", "Adicionar"),
        ("d", "delete_host", "Remover"),
        ("p", "switch_profile", "Perfil"),
        ("b", "run_dns_benchmark", "Bench DNS"),
        ("u", "refresh_services", "Atualizar"),
        ("space", "toggle_pause", "Pausar"),
        ("r", "reset_stats", "Zerar"),
        ("q", "quit", "Sair"),
    ]

    def __init__(
        self,
        store: ProfileStore | None = None,
        profile: str | None = None,
        poll_interval: float = POLL_INTERVAL_S,
        probe_timeout: float = PROBE_TIMEOUT_S,
        dns_rounds: int = BENCHMARK_ROUNDS,
        services_refresh_interval: float = SERVICES_REFRESH_INTERVAL_S,
    ) -> None:
        super().__init__()
        self.store = store or ProfileStore()
        available = self.store.get_profile_names()
        if profile and profile in available:
            self.current_profile = profile
        else:
            self.current_profile = available[0]

        self.poll_interval = poll_interval
        self.probe_timeout = probe_timeout
        self.dns_rounds = dns_rounds
        self.services_refresh_interval = services_refresh_interval
        self.paused: bool = False
        self.stats: dict[str, HostStats] = {}
        self.selected_key: str | None = None
        self._monitor_task: asyncio.Task[None] | None = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent(initial=TAB_MONITOR, id="main-tabs"):
            with TabPane("[1] Monitor de Rede", id=TAB_MONITOR):
                yield Static("", id="status-bar")
                yield DataTable(
                    id="hosts-table", cursor_type="row", zebra_stripes=True
                )
                with Vertical(id="metrics-panel"):
                    yield Static(
                        "Selecione um host para visualizar métricas",
                        id="metrics-header",
                    )
                    yield Sparkline(
                        data=[], summary_function=max, id="latency-sparkline"
                    )
                    yield Static("", id="metrics-summary")
                yield RichLog(
                    id="event-log", markup=True, highlight=False, max_lines=300
                )

            with TabPane("[2] Benchmark DNS", id=TAB_DNS):
                yield DNSBenchmarkPane(
                    rounds=self.dns_rounds,
                    on_log=self._log_event,
                    id="dns-pane",
                )

            with TabPane("[3] Status de Serviços", id=TAB_SERVICES):
                yield ServiceStatusPane(
                    refresh_interval=self.services_refresh_interval,
                    on_status_change=self._handle_service_status_change,
                    on_log=self._log_event,
                    id="services-pane",
                )
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#hosts-table", DataTable)
        table.border_title = "Hosts Monitorados"
        table.add_column("Nome", key="name")
        table.add_column("Host", key="host")
        table.add_column("Porta TCP", key="tcp")
        table.add_column("Latência", key="latency")
        table.add_column("Média", key="avg")
        table.add_column("Jitter", key="jitter")
        table.add_column("Perda (%)", key="loss")
        table.add_column("Status", key="status")

        metrics_panel = self.query_one("#metrics-panel", Vertical)
        metrics_panel.border_title = (
            "Métricas do Host Selecionado (Últimas 60 Amostras)"
        )

        log = self.query_one("#event-log", RichLog)
        log.border_title = "Log de Eventos em Tempo Real"

        self._load_profile(self.current_profile, log_switch=False)
        self._log_event(
            "info",
            f"NetPulse v2.0 iniciado com perfil [bold cyan]{self.current_profile}[/] "
            f"({len(self.stats)} hosts).",
        )
        self._start_monitor_loop()
        table.focus()

    async def on_unmount(self) -> None:
        await self._stop_monitor_loop()

    # ==================== Ciclo de Monitoramento (Aba 1) ====================

    def _start_monitor_loop(self) -> None:
        if self._monitor_task is None or self._monitor_task.done():
            self._monitor_task = asyncio.create_task(
                self._monitor_loop(),
                name="netpulse-monitor-loop",
            )

    async def _stop_monitor_loop(self) -> None:
        if self._monitor_task is not None and not self._monitor_task.done():
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass
        self._monitor_task = None

    async def _monitor_loop(self) -> None:
        """Loop assíncrono em background sem sobreposição de sondagens."""
        try:
            while True:
                started = time.monotonic()
                if not self.paused and self.stats:
                    targets = [st.target for st in self.stats.values()]
                    results = await probe_all(targets, timeout=self.probe_timeout)
                    self._apply_probe_results(results)

                elapsed = time.monotonic() - started
                sleep_for = max(0.25, self.poll_interval - elapsed)
                await asyncio.sleep(sleep_for)
        except asyncio.CancelledError:
            return

    def _apply_probe_results(
        self, results: list[tuple[HostTarget, object]]
    ) -> None:
        table = self.query_one("#hosts-table", DataTable)

        for target, result in results:
            st = self.stats.get(target.key)
            if st is None:
                continue

            events = st.record(result)  # type: ignore[arg-type]
            self._update_table_row(table, st)
            for event in events:
                self._log_host_event(event)

        self._refresh_status_bar()
        self._refresh_metrics_panel()

    # ==================== Atualização Visual (Aba 1) ====================

    def _load_profile(self, profile_name: str, *, log_switch: bool = True) -> None:
        self.current_profile = profile_name
        self.sub_title = f"Perfil: {profile_name}"
        targets = self.store.get_targets(profile_name)

        self.stats = {target.key: HostStats(target=target) for target in targets}
        self.selected_key = targets[0].key if targets else None

        table = self.query_one("#hosts-table", DataTable)
        table.clear(columns=False)
        for st in self.stats.values():
            self._add_table_row(table, st)

        if targets:
            table.move_cursor(row=0, column=0)

        self._refresh_status_bar()
        self._refresh_metrics_panel()

        if log_switch:
            self._log_event(
                "info",
                f"Perfil alterado para [bold cyan]{profile_name}[/] "
                f"({len(targets)} hosts).",
            )

    def _add_table_row(self, table: DataTable, st: HostStats) -> None:
        tcp_str = self._format_tcp(st)
        table.add_row(
            st.target.name,
            st.target.host,
            tcp_str,
            "[dim]...[/]",
            "[dim]—[/]",
            "[dim]—[/]",
            "0.0%",
            "[dim]○ INICIANDO[/]",
            key=st.target.key,
        )

    def _update_table_row(self, table: DataTable, st: HostStats) -> None:
        key = st.target.key
        tcp_str = self._format_tcp(st)
        lat_str = self._format_latency(st.last_ms)
        avg_str = f"{st.avg_ms:.1f} ms" if st.avg_ms is not None else "[dim]—[/]"
        jit_str = f"{st.jitter:.1f} ms" if st.received > 1 else "[dim]0.0 ms[/]"
        loss_str = self._format_loss(st.loss_pct)
        status_str = self._format_status(st.status)

        table.update_cell(key, "tcp", tcp_str, update_width=True)
        table.update_cell(key, "latency", lat_str, update_width=True)
        table.update_cell(key, "avg", avg_str, update_width=True)
        table.update_cell(key, "jitter", jit_str, update_width=True)
        table.update_cell(key, "loss", loss_str, update_width=True)
        table.update_cell(key, "status", status_str, update_width=True)

    def _refresh_status_bar(self) -> None:
        online = sum(1 for st in self.stats.values() if st.status == "ONLINE")
        unstable = sum(1 for st in self.stats.values() if st.status == "UNSTABLE")
        offline = sum(1 for st in self.stats.values() if st.status == "OFFLINE")
        total = len(self.stats)

        state_badge = (
            "[bold black on yellow] PAUSADO [/]"
            if self.paused
            else "[bold black on green] MONITORANDO [/]"
        )

        self.query_one("#status-bar", Static).update(
            f"{state_badge}  "
            f"Perfil: [bold cyan]{self.current_profile}[/]  │  "
            f"Total: [bold]{total}[/]  │  "
            f"[bold green]● {online} Online[/]  "
            f"[bold yellow]● {unstable} Instável[/]  "
            f"[bold red]● {offline} Offline[/]"
        )

    def _refresh_metrics_panel(self) -> None:
        header = self.query_one("#metrics-header", Static)
        sparkline = self.query_one("#latency-sparkline", Sparkline)
        summary = self.query_one("#metrics-summary", Static)

        if not self.selected_key or self.selected_key not in self.stats:
            header.update("Nenhum host selecionado")
            sparkline.data = []
            summary.update("Adicione um host com a tecla [bold]a[/] para começar.")
            return

        st = self.stats[self.selected_key]
        port_suffix = f":{st.target.port}" if st.target.port is not None else ""
        status_badge = self._format_status(st.status)
        header.update(
            f"{st.target.name} ([cyan]{st.target.host}{port_suffix}[/])  "
            f"{status_badge}  [dim]— {len(st.history)}/60 amostras[/]"
        )

        sparkline.data = list(st.history)

        min_s = f"{st.min_ms:.1f} ms" if st.min_ms is not None else "—"
        avg_s = f"{st.avg_ms:.1f} ms" if st.avg_ms is not None else "—"
        max_s = f"{st.max_ms:.1f} ms" if st.max_ms is not None else "—"
        summary.update(
            f"[bold]Mín:[/] [green]{min_s}[/]  │  "
            f"[bold]Méd:[/] [cyan]{avg_s}[/]  │  "
            f"[bold]Máx:[/] [yellow]{max_s}[/]  │  "
            f"[bold]Jitter:[/] {st.jitter:.1f} ms  │  "
            f"[bold]Enviados:[/] {st.sent}  │  "
            f"[bold]Perdidos:[/] [red]{st.lost}[/] ({st.loss_pct:.1f}%)"
        )

    # ==================== Formatação Semântica ====================

    @staticmethod
    def _format_tcp(st: HostStats) -> str:
        if st.target.port is None:
            return "[dim]—[/]"
        if st.tcp_ok is None:
            return f"[dim]{st.target.port} ...[/]"
        if st.tcp_ok:
            return f"[bold green]{st.target.port} OK[/]"
        return f"[bold red]{st.target.port} ERR[/]"

    @staticmethod
    def _format_latency(latency_ms: float | None) -> str:
        if latency_ms is None:
            return "[bold red]TIMEOUT[/]"
        if latency_ms > 100.0:
            return f"[bold yellow]{latency_ms:.1f} ms[/]"
        return f"[green]{latency_ms:.1f} ms[/]"

    @staticmethod
    def _format_loss(loss_pct: float) -> str:
        if loss_pct >= 20.0:
            return f"[bold red]{loss_pct:.1f}%[/]"
        if loss_pct > 0.0:
            return f"[yellow]{loss_pct:.1f}%[/]"
        return f"[green]{loss_pct:.1f}%[/]"

    @staticmethod
    def _format_status(status: str) -> str:
        mapping = {
            "ONLINE": "[bold green]● ONLINE[/]",
            "UNSTABLE": "[bold yellow]● INSTÁVEL[/]",
            "OFFLINE": "[bold red]● OFFLINE[/]",
            "INIT": "[dim]○ INICIANDO[/]",
        }
        return mapping.get(status, "[dim]○ INICIANDO[/]")

    # ==================== Log de Eventos & Alertas ====================

    def _log_event(self, level: str, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        palette = {
            "down": ("bold red", "QUEDA  "),
            "up": ("bold green", "OK     "),
            "spike": ("bold yellow", "PICO   "),
            "tcp_down": ("bold yellow", "TCP    "),
            "tcp_up": ("bold green", "TCP    "),
            "service_outage": ("bold red", "SERVIÇO"),
            "service_degraded": ("bold yellow", "SERVIÇO"),
            "service_ok": ("bold green", "SERVIÇO"),
            "info": ("bold cyan", "INFO   "),
            "warn": ("bold yellow", "AVISO  "),
        }
        style, tag = palette.get(level, ("white", "LOG    "))
        log = self.query_one("#event-log", RichLog)
        log.write(f"[dim][{timestamp}][/] [{style}][{tag}][/] {message}")

    def _log_host_event(self, event: HostEvent) -> None:
        self._log_event(event.kind, event.message)

    def _handle_service_status_change(
        self, result: ServiceCheckResult, prev_status: str
    ) -> None:
        svc_name = result.service.name
        if result.status == SERVICE_OUTAGE:
            self._log_event(
                "service_outage",
                f"[bold]{svc_name}[/] está [bold red]FORA DO AR[/] — {result.detail}",
            )
            self.notify(
                f"{svc_name}: {result.detail}",
                title="Serviço Fora do Ar",
                severity="error",
                timeout=6,
            )
        elif result.status == SERVICE_DEGRADED:
            self._log_event(
                "service_degraded",
                f"[bold]{svc_name}[/] está [bold yellow]DEGRADADO[/] — {result.detail}",
            )
            self.notify(
                f"{svc_name}: {result.detail}",
                title="Serviço Degradado",
                severity="warning",
                timeout=5,
            )
        elif result.status == SERVICE_OPERATIONAL and prev_status in (
            SERVICE_DEGRADED,
            SERVICE_OUTAGE,
        ):
            self._log_event(
                "service_ok",
                f"[bold]{svc_name}[/] voltou ao normal ([bold green]OPERACIONAL[/]).",
            )
            self.notify(
                f"{svc_name} voltou a operar normalmente.",
                title="Serviço Recuperado",
                severity="information",
                timeout=4,
            )

    # ==================== Eventos da Tabela ====================

    def on_data_table_row_highlighted(
        self, event: DataTable.RowHighlighted
    ) -> None:
        if (
            event.data_table.id == "hosts-table"
            and event.row_key
            and event.row_key.value in self.stats
        ):
            self.selected_key = str(event.row_key.value)
            self._refresh_metrics_panel()

    # ==================== Navegação entre Abas ====================

    def action_switch_tab(self, tab_id: str) -> None:
        tabs = self.query_one("#main-tabs", TabbedContent)
        tabs.active = tab_id
        focus_map = {
            TAB_MONITOR: "#hosts-table",
            TAB_DNS: "#dns-table",
            TAB_SERVICES: "#services-table",
        }
        target_id = focus_map.get(tab_id)
        if target_id:
            self.query_one(target_id, DataTable).focus()

    # ==================== Ações / Atalhos ====================

    def action_run_dns_benchmark(self) -> None:
        tabs = self.query_one("#main-tabs", TabbedContent)
        if tabs.active != TAB_DNS:
            tabs.active = TAB_DNS
        self.query_one("#dns-pane", DNSBenchmarkPane).start_benchmark()

    def action_refresh_services(self) -> None:
        tabs = self.query_one("#main-tabs", TabbedContent)
        if tabs.active != TAB_SERVICES:
            tabs.active = TAB_SERVICES
        self.query_one("#services-pane", ServiceStatusPane).trigger_refresh(
            manual=True
        )

    def action_add_host(self) -> None:
        tabs = self.query_one("#main-tabs", TabbedContent)
        if tabs.active != TAB_MONITOR:
            tabs.active = TAB_MONITOR

        def _handle_result(target: HostTarget | None) -> None:
            if target is None:
                return
            if not self.store.add_target(self.current_profile, target):
                self._log_event(
                    "warn",
                    f"Host [bold]{target.key}[/] já existe no perfil {self.current_profile}.",
                )
                return

            st = HostStats(target=target)
            self.stats[target.key] = st
            table = self.query_one("#hosts-table", DataTable)
            self._add_table_row(table, st)

            if self.selected_key is None:
                self.selected_key = target.key
                table.move_cursor(row=0, column=0)

            self._refresh_status_bar()
            self._refresh_metrics_panel()
            port_txt = f":{target.port}" if target.port is not None else ""
            self._log_event(
                "info",
                f"Host adicionado: [bold]{target.name}[/] ({target.host}{port_txt}).",
            )

        self.push_screen(AddHostModal(), _handle_result)

    def action_delete_host(self) -> None:
        tabs = self.query_one("#main-tabs", TabbedContent)
        if tabs.active != TAB_MONITOR:
            tabs.active = TAB_MONITOR

        if not self.selected_key or self.selected_key not in self.stats:
            self._log_event("warn", "Nenhum host selecionado para remover.")
            return

        target = self.stats[self.selected_key].target

        def _handle_confirm(confirmed: bool) -> None:
            if not confirmed:
                return
            self.store.remove_target(self.current_profile, target.key)
            self.stats.pop(target.key, None)

            table = self.query_one("#hosts-table", DataTable)
            table.remove_row(target.key)

            remaining = list(self.stats.keys())
            self.selected_key = remaining[0] if remaining else None
            if remaining:
                table.move_cursor(row=0, column=0)

            self._refresh_status_bar()
            self._refresh_metrics_panel()
            self._log_event(
                "info",
                f"Host removido: [bold]{target.name}[/] ({target.host}).",
            )

        self.push_screen(ConfirmDeleteModal(target), _handle_confirm)

    def action_switch_profile(self) -> None:
        tabs = self.query_one("#main-tabs", TabbedContent)
        if tabs.active != TAB_MONITOR:
            tabs.active = TAB_MONITOR

        def _handle_profile(chosen: str | None) -> None:
            if not chosen or chosen == self.current_profile:
                return
            self.run_worker(self._restart_with_profile(chosen), exclusive=True)

        self.push_screen(
            ProfileSelectModal(self.store.profiles, self.current_profile),
            _handle_profile,
        )

    async def _restart_with_profile(self, profile_name: str) -> None:
        await self._stop_monitor_loop()
        self._load_profile(profile_name, log_switch=True)
        self._start_monitor_loop()

    def action_toggle_pause(self) -> None:
        self.paused = not self.paused
        self._refresh_status_bar()
        if self.paused:
            self._log_event("warn", "Monitoramento pausado pelo usuário.")
        else:
            self._log_event("info", "Monitoramento retomado.")

    def action_reset_stats(self) -> None:
        table = self.query_one("#hosts-table", DataTable)
        for st in self.stats.values():
            st.reset()
            table.update_cell(
                st.target.key, "tcp", self._format_tcp(st), update_width=True
            )
            table.update_cell(st.target.key, "latency", "[dim]...[/]", update_width=True)
            table.update_cell(st.target.key, "avg", "[dim]—[/]", update_width=True)
            table.update_cell(st.target.key, "jitter", "[dim]—[/]", update_width=True)
            table.update_cell(st.target.key, "loss", "0.0%", update_width=True)
            table.update_cell(
                st.target.key, "status", "[dim]○ INICIANDO[/]", update_width=True
            )

        self.query_one("#event-log", RichLog).clear()
        self._refresh_status_bar()
        self._refresh_metrics_panel()
        self._log_event("info", "Estatísticas zeradas e log limpo.")
