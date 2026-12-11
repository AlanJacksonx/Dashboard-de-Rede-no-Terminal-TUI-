from __future__ import annotations

import json
from pathlib import Path

from core.models import HostTarget

DEFAULT_HOSTS_FILE = Path(__file__).resolve().parent.parent / "hosts.json"

DEFAULT_PROFILES: dict[str, list[dict[str, object]]] = {
    "geral": [
        {"name": "Gateway Local", "host": "192.168.1.1"},
        {"name": "Cloudflare DNS", "host": "1.1.1.1", "port": 443},
        {"name": "Google DNS", "host": "8.8.8.8", "port": 53},
        {"name": "GitHub", "host": "github.com", "port": 443},
        {"name": "Google", "host": "google.com", "port": 443},
    ],
    "dns": [
        {"name": "Cloudflare Primary", "host": "1.1.1.1", "port": 53},
        {"name": "Cloudflare Secondary", "host": "1.0.0.1", "port": 53},
        {"name": "Google Primary", "host": "8.8.8.8", "port": 53},
        {"name": "Google Secondary", "host": "8.8.4.4", "port": 53},
        {"name": "Quad9", "host": "9.9.9.9", "port": 53},
        {"name": "OpenDNS", "host": "208.67.222.222", "port": 53},
    ],
    "games": [
        {"name": "Riot / LoL BR", "host": "104.160.131.3"},
        {"name": "Steam Store", "host": "store.steampowered.com", "port": 443},
        {"name": "Discord", "host": "discord.com", "port": 443},
        {"name": "Twitch", "host": "twitch.tv", "port": 443},
        {"name": "Cloudflare Warp", "host": "1.1.1.1", "port": 443},
    ],
}


class ProfileStore:
    """Gerencia leitura e persistência de perfis de hosts em JSON."""

    def __init__(self, path: Path | str = DEFAULT_HOSTS_FILE) -> None:
        self.path = Path(path)
        self.profiles: dict[str, list[HostTarget]] = {}
        self.load()

    def load(self) -> dict[str, list[HostTarget]]:
        """Carrega perfis do arquivo JSON, criando o padrão se não existir."""
        if not self.path.exists():
            self.profiles = self._build_default_profiles()
            self.save()
            return self.profiles

        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not raw:
                raise ValueError("Arquivo hosts.json inválido ou vazio.")

            parsed: dict[str, list[HostTarget]] = {}
            for profile_name, entries in raw.items():
                if not isinstance(entries, list):
                    continue
                targets: list[HostTarget] = []
                seen_keys: set[str] = set()
                for item in entries:
                    if not isinstance(item, dict):
                        continue
                    try:
                        target = HostTarget.from_dict(item)
                    except (KeyError, ValueError, TypeError):
                        continue
                    if target.name and target.host and target.key not in seen_keys:
                        targets.append(target)
                        seen_keys.add(target.key)
                parsed[str(profile_name)] = targets

            if not parsed:
                self.profiles = self._build_default_profiles()
                self.save()
            else:
                self.profiles = parsed
        except (OSError, json.JSONDecodeError, ValueError):
            self.profiles = self._build_default_profiles()
            self.save()

        return self.profiles

    def save(self) -> None:
        """Salva os perfis atuais em disco em formato JSON legível."""
        payload = {
            profile: [target.to_dict() for target in targets]
            for profile, targets in self.profiles.items()
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def get_profile_names(self) -> list[str]:
        return list(self.profiles.keys())

    def get_targets(self, profile_name: str) -> list[HostTarget]:
        return list(self.profiles.get(profile_name, []))

    def add_target(self, profile_name: str, target: HostTarget) -> bool:
        """Adiciona um alvo ao perfil e persiste. Retorna False se já existir."""
        targets = self.profiles.setdefault(profile_name, [])
        if any(existing.key == target.key for existing in targets):
            return False
        targets.append(target)
        self.save()
        return True

    def remove_target(self, profile_name: str, key: str) -> bool:
        """Remove um alvo do perfil pela chave e persiste."""
        targets = self.profiles.get(profile_name, [])
        new_targets = [t for t in targets if t.key != key]
        if len(new_targets) == len(targets):
            return False
        self.profiles[profile_name] = new_targets
        self.save()
        return True

    @staticmethod
    def _build_default_profiles() -> dict[str, list[HostTarget]]:
        return {
            name: [HostTarget.from_dict(item) for item in items]
            for name, items in DEFAULT_PROFILES.items()
        }
