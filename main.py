from __future__ import annotations

import argparse
import sys
from pathlib import Path

from core.storage import DEFAULT_HOSTS_FILE, ProfileStore
from ui.app import NetPulseApp


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="netpulse",
        description="NetPulse TUI — Dashboard de Monitoramento de Rede no Terminal",
    )
    parser.add_argument(
        "--profile",
        "-p",
        type=str,
        default=None,
        help="Nome do perfil definido em hosts.json (ex: geral, dns, games).",
    )
    parser.add_argument(
        "--hosts-file",
        type=Path,
        default=DEFAULT_HOSTS_FILE,
        help="Caminho alternativo para o arquivo hosts.json.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    store = ProfileStore(path=args.hosts_file)
    available = store.get_profile_names()

    if args.profile is not None and args.profile not in available:
        profiles_list = ", ".join(available)
        print(
            f"Erro: perfil '{args.profile}' não encontrado em {store.path}.\n"
            f"Perfis disponíveis: {profiles_list}",
            file=sys.stderr,
        )
        return 1

    app = NetPulseApp(store=store, profile=args.profile)
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
