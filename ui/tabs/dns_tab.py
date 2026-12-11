from __future__ import annotations

import asyncio
from collections.abc import Callable

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, DataTable, ProgressBar, Static

from core.dns_bench import (
    DEFAULT_DNS_DOMAINS,
    DNSServer,
    DNSServerStats,
    benchmark_dns_round,
    get_default_dns_servers,
)

BENCHMARK_ROUNDS = 5
DNS_TIMEOUT_S = 2.0


class DNSBenchmarkPane(Vertical):
    """Aba 2: Benchmark real de servidores DNS via consultas UDP/53."""

    def __init__(
        self,
        *,
        servers: list[DNSServer] | None = None,
        domains: tuple[str, ...] = DEFAULT_DNS_DOMAINS,
        rounds: int = BENCHMARK_ROUNDS,
        timeout: float = DNS_TIMEOUT_S,
        on_log: Callable[[str, str], None] | None = None,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self.servers = servers or get_default_dns_servers()
        self.domains = domains
        self.rounds = rounds
        self.timeout = timeout
        self._on_log = on_log
        self.stats: dict[str, DNSServerStats] = {
            srv.key: DNSServerStats(server=srv) for srv in self.servers
        }
        self._bench_task: asyncio.Task[None] | None = None
        self.running: bool = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="dns-controls"):
            yield Static(
                "Pronto para testar resolução DNS real (UDP/53). "
                "Pressione [bold cyan]b[/] ou clique em [bold]Benchmark Completo[/].",
                id="dns-summary",
            )
            yield Button(
                "▶ Benchmark Completo (b)",
                id="btn-dns-bench",
                variant="primary",
            )
        with Horizontal(id="dns-progress-row"):
            yield Static("Progresso:", id="dns-progress-label")
            yield ProgressBar(
                total=self.rounds * len(self.domains),
                show_eta=False,
                id="dns-progress",
            )
        yield DataTable(id="dns-table", cursor_type="row", zebra_stripes=True)
        yield Static(
            f"Domínios testados: [cyan]{', '.join(self.domains)}[/]  │  "
            f"Rodadas: [bold]{self.rounds}[/]  │  Protocolo: [bold]UDP/53 (Tipo A)[/]",
            id="dns-recommendation",
        )

    def on_mount(self) -> None:
        table = self.query_one("#dns-table", DataTable)
        table.border_title = "Ranking de Servidores DNS (Mais Rápido → Mais Lento)"
        table.add_column("Ranking", key="rank")
        table.add_column("Servidor", key="name")
        table.add_column("IP", key="ip")
        table.add_column("Atual", key="last")
        table.add_column("Média", key="avg")
        table.add_column("Mín / Máx", key="minmax")
        table.add_column("Sucesso", key="success")

        self._render_table()

    async def on_unmount(self) -> None:
        await self.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-dns-bench":
            self.start_benchmark()

    def start_benchmark(self) -> None:
        """Dispara o benchmark completo em background sem travar a UI."""
        if self.running:
            return
        self._bench_task = asyncio.create_task(
            self._run_benchmark(),
            name="netpulse-dns-benchmark",
        )

    async def stop(self) -> None:
        """Cancela qualquer benchmark em andamento de forma segura."""
        if self._bench_task is not None and not self._bench_task.done():
            self._bench_task.cancel()
            try:
                await self._bench_task
            except asyncio.CancelledError:
                pass
        self._bench_task = None
        self.running = False

    async def _run_benchmark(self) -> None:
        self.running = True
        button = self.query_one("#btn-dns-bench", Button)
        progress = self.query_one("#dns-progress", ProgressBar)
        summary = self.query_one("#dns-summary", Static)
        recommendation = self.query_one("#dns-recommendation", Static)

        total_steps = self.rounds * len(self.domains)
        button.disabled = True
        progress.update(total=total_steps, progress=0)

        for st in self.stats.values():
            st.reset()
        self._render_table()

        if self._on_log:
            self._on_log(
                "info",
                f"Benchmark DNS iniciado ({len(self.servers)} servidores × "
                f"{self.rounds} rodadas).",
            )

        step = 0
        try:
            for round_idx in range(1, self.rounds + 1):
                for domain in self.domains:
                    summary.update(
                        f"[bold yellow]● EXECUTANDO[/]  "
                        f"Rodada [bold]{round_idx}/{self.rounds}[/] — "
                        f"resolvendo [cyan]{domain}[/]..."
                    )
                    results = await benchmark_dns_round(
                        self.servers, domain, timeout=self.timeout
                    )
                    for srv, latency_ms in results:
                        self.stats[srv.key].record(latency_ms)

                    step += 1
                    progress.update(progress=step)
                    self._render_table()

            best = self._get_best_server()
            if best is not None and best.avg_ms is not None:
                summary.update(
                    f"[bold green]● CONCLUÍDO[/]  "
                    f"Mais rápido: [bold green]★ {best.server.name}[/] "
                    f"([cyan]{best.server.ip}[/]) — média [bold green]{best.avg_ms:.1f} ms[/]"
                )
                recommendation.update(
                    f"[bold green]★ RECOMENDAÇÃO:[/] Use [bold]{best.server.name}[/] "
                    f"([cyan]{best.server.ip}[/]) — média de [bold green]{best.avg_ms:.1f} ms[/] "
                    f"com [bold]{best.success_rate:.0f}%[/] de sucesso."
                )
                if self._on_log:
                    self._on_log(
                        "up",
                        f"Benchmark DNS concluído — mais rápido: "
                        f"[bold]{best.server.name}[/] ({best.server.ip}, "
                        f"{best.avg_ms:.1f} ms).",
                    )
            else:
                summary.update(
                    "[bold red]● CONCLUÍDO[/]  Nenhum servidor DNS respondeu às consultas."
                )
                recommendation.update(
                    "[bold red]Sem resposta DNS.[/] Verifique sua conexão com a internet "
                    "ou regras de firewall na porta UDP/53."
                )
                if self._on_log:
                    self._on_log(
                        "warn",
                        "Benchmark DNS concluído sem respostas válidas (verifique a rede).",
                    )
        except asyncio.CancelledError:
            return
        finally:
            self.running = False
            if button.is_mounted:
                button.disabled = False

    def _sorted_stats(self) -> list[DNSServerStats]:
        def sort_key(st: DNSServerStats) -> tuple[int, float, float]:
            if st.avg_ms is None:
                return (1, float("inf"), 0.0)
            return (0, st.avg_ms, -st.success_rate)

        return sorted(self.stats.values(), key=sort_key)

    def _get_best_server(self) -> DNSServerStats | None:
        ordered = self._sorted_stats()
        if ordered and ordered[0].avg_ms is not None:
            return ordered[0]
        return None

    def _render_table(self) -> None:
        table = self.query_one("#dns-table", DataTable)
        table.clear(columns=False)

        ordered = self._sorted_stats()
        for idx, st in enumerate(ordered, start=1):
            is_best = idx == 1 and st.avg_ms is not None

            if is_best:
                rank_str = "[bold green]#1 ★ MAIS RÁPIDO[/]"
                name_str = f"[bold green]{st.server.name}[/]"
                ip_str = f"[bold cyan]{st.server.ip}[/]"
            elif st.avg_ms is not None:
                rank_str = f"[bold]#{idx}[/]"
                name_str = st.server.name
                ip_str = f"[cyan]{st.server.ip}[/]"
            else:
                rank_str = "[dim]—[/]"
                name_str = f"[dim]{st.server.name}[/]"
                ip_str = f"[dim]{st.server.ip}[/]"

            if st.attempts == 0:
                last_str = "[dim]—[/]"
                avg_str = "[dim]—[/]"
                minmax_str = "[dim]—[/]"
                succ_str = "[dim]—[/]"
            else:
                if st.last_ms is None:
                    last_str = "[bold red]TIMEOUT[/]"
                elif st.last_ms > 100.0:
                    last_str = f"[yellow]{st.last_ms:.1f} ms[/]"
                else:
                    last_str = f"[green]{st.last_ms:.1f} ms[/]"

                if st.avg_ms is None:
                    avg_str = "[bold red]FALHA[/]"
                    minmax_str = "[dim]—[/]"
                else:
                    avg_color = "bold green" if is_best else (
                        "yellow" if st.avg_ms > 100.0 else "green"
                    )
                    avg_str = f"[{avg_color}]{st.avg_ms:.1f} ms[/]"
                    minmax_str = f"{st.min_ms:.1f} / {st.max_ms:.1f} ms"

                if st.success_rate >= 95.0:
                    succ_str = f"[green]{st.success_rate:.0f}%[/]"
                elif st.success_rate >= 50.0:
                    succ_str = f"[yellow]{st.success_rate:.0f}%[/]"
                else:
                    succ_str = f"[bold red]{st.success_rate:.0f}%[/]"

            table.add_row(
                rank_str,
                name_str,
                ip_str,
                last_str,
                avg_str,
                minmax_str,
                succ_str,
                key=st.server.key,
            )
