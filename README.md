# NetPulse TUI v2.0

Dashboard assíncrono de monitoramento de rede, benchmark DNS e status de serviços no terminal, construído com Python (`asyncio`), [Textual](https://textual.textualize.io/) e `httpx`.

## Abas e Funcionalidades

1. **`[1] Monitor de Rede`:**
   - Ping ICMP assíncrono via subprocesso do SO (sem exigir admin/root, compatível com Windows PT-BR/EN e Linux) + checagem opcional de porta TCP.
   - Painel de métricas ao vivo com gráfico `Sparkline` das últimas 60 amostras (Mín / Méd / Máx / Jitter / Perda %).
   - Perfis persistentes em `hosts.json` (`geral`, `dns`, `games`) e Log de Eventos em tempo real (`RichLog`).
2. **`[2] Benchmark DNS`:**
   - Consultas DNS reais (tipo `A` via UDP/53 em `asyncio` puro, sem dependências extras) contra Cloudflare, Google, Quad9, OpenDNS, AdGuard e DNS do Sistema/Gateway.
   - Ranking automático do mais rápido (`★ MAIS RÁPIDO`) ao mais lento, barra de progresso (`ProgressBar`) e recomendação final.
3. **`[3] Status de Serviços` (Mini-DownDetector):**
   - Arquitetura híbrida com APIs oficiais Statuspage (GitHub, Cloudflare, Discord, OpenAI, Vercel, Reddit, Twitch) e checagem HTTP direta por TTFB (Google, YouTube, WhatsApp Web, Steam, Instagram).
   - Atualização automática a cada 60s + atualização manual (`u`), alertas `[SERVIÇO]` no `RichLog` e notificações toast ao detectar mudanças de estado.

## Instalação e Execução

### Windows (PowerShell / Windows Terminal)

```powershell
# Ativar ambiente virtual existente (ou criar: python -m venv .venv)
.\.venv\Scripts\Activate.ps1

# Instalar dependências
pip install -r requirements.txt

# Executar com perfil padrão (geral)
python main.py

# Executar com um perfil específico
python main.py --profile dns
```

### Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python3 main.py
python3 main.py --profile games
```

## Atalhos de Teclado

| Tecla | Ação |
| --- | --- |
| `1` / `2` / `3` | Alternar entre Monitor de Rede, Benchmark DNS e Status de Serviços |
| `↑` / `↓` | Navegar nas tabelas / selecionar host para métricas |
| `a` | Adicionar novo host (Aba 1) |
| `d` | Remover host selecionado (Aba 1) |
| `p` | Trocar perfil em `hosts.json` (Aba 1) |
| `b` | Iniciar Benchmark Completo de DNS (Aba 2) |
| `u` | Forçar atualização de Status de Serviços (Aba 3) |
| `space` | Pausar / retomar monitoramento de rede |
| `r` | Zerar estatísticas e limpar log |
| `q` | Sair |

## Estrutura do Projeto

```text
.
├── main.py                  # Ponto de entrada e CLI (--profile)
├── hosts.json               # Perfis persistentes (criado automaticamente)
├── requirements.txt         # Dependências (textual, httpx)
├── core/
│   ├── models.py            # Dataclasses HostTarget, ProbeResult e HostStats
│   ├── monitor.py           # Motor assíncrono de Ping ICMP e checagem TCP
│   ├── storage.py           # Leitura e persistência de perfis em JSON
│   ├── dns_bench.py         # Motor assíncrono de benchmark DNS UDP/53
│   └── service_status.py    # Monitor híbrido Statuspage + HTTP Check
└── ui/
    ├── app.py               # Aplicação Textual principal com TabbedContent
    ├── modals.py            # Modais de adicionar, remover e trocar perfil
    ├── styles.tcss          # Tema escuro moderno (TCSS)
    └── tabs/
        ├── dns_tab.py       # Aba 2: Benchmark DNS
        └── services_tab.py  # Aba 3: Status de Serviços
```
