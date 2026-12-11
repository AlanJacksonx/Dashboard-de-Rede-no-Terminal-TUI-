from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from core.models import HostTarget


class AddHostModal(ModalScreen[HostTarget | None]):
    """Modal para adicionar um novo alvo ao perfil atual."""

    BINDINGS = [("escape", "cancel", "Cancelar")]

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog"):
            yield Static("Adicionar Novo Host", classes="modal-title")

            yield Label("Nome de exibição:", classes="modal-label")
            yield Input(
                placeholder="Ex: Servidor Web",
                id="input-name",
                classes="modal-input",
            )

            yield Label("Host ou Endereço IP:", classes="modal-label")
            yield Input(
                placeholder="Ex: 1.1.1.1 ou exemplo.com",
                id="input-host",
                classes="modal-input",
            )

            yield Label("Porta TCP (opcional):", classes="modal-label")
            yield Input(
                placeholder="Ex: 443 (deixe vazio para apenas ICMP)",
                id="input-port",
                classes="modal-input",
            )

            yield Static("", id="modal-error", classes="modal-error")

            with Horizontal(classes="modal-buttons"):
                yield Button("Cancelar", id="btn-cancel", variant="default")
                yield Button("Adicionar", id="btn-confirm", variant="success")

    def on_mount(self) -> None:
        self.query_one("#input-name", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-confirm":
            self._submit()

    def on_input_submitted(self, _: Input.Submitted) -> None:
        self._submit()

    def _submit(self) -> None:
        name = self.query_one("#input-name", Input).value.strip()
        host = self.query_one("#input-host", Input).value.strip()
        raw_port = self.query_one("#input-port", Input).value.strip()
        error_widget = self.query_one("#modal-error", Static)

        if not name:
            error_widget.update("Informe um nome para o host.")
            self.query_one("#input-name", Input).focus()
            return

        if not host or " " in host:
            error_widget.update("Informe um host ou IP válido (sem espaços).")
            self.query_one("#input-host", Input).focus()
            return

        port: int | None = None
        if raw_port:
            try:
                port = int(raw_port)
                if not (1 <= port <= 65535):
                    raise ValueError
            except ValueError:
                error_widget.update("Porta TCP deve ser um número entre 1 e 65535.")
                self.query_one("#input-port", Input).focus()
                return

        self.dismiss(HostTarget(name=name, host=host, port=port))


class ConfirmDeleteModal(ModalScreen[bool]):
    """Modal de confirmação para remover o host selecionado."""

    BINDINGS = [("escape", "cancel", "Cancelar")]

    def __init__(self, target: HostTarget) -> None:
        super().__init__()
        self.target = target

    def compose(self) -> ComposeResult:
        port_info = f":{self.target.port}" if self.target.port is not None else ""
        with Vertical(classes="modal-dialog modal-dialog-danger"):
            yield Static("Remover Host", classes="modal-title modal-title-danger")
            yield Static(
                f"Deseja remover [bold]{self.target.name}[/] "
                f"([cyan]{self.target.host}{port_info}[/]) do perfil atual?",
                classes="modal-message",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancelar", id="btn-cancel", variant="default")
                yield Button("Remover", id="btn-delete", variant="error")

    def on_mount(self) -> None:
        self.query_one("#btn-delete", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "btn-delete")


class ProfileSelectModal(ModalScreen[str | None]):
    """Modal para selecionar e trocar o perfil ativo em hosts.json."""

    BINDINGS = [("escape", "cancel", "Cancelar")]

    def __init__(
        self,
        profiles: dict[str, list[HostTarget]],
        current_profile: str,
    ) -> None:
        super().__init__()
        self.profiles = profiles
        self.current_profile = current_profile

    def compose(self) -> ComposeResult:
        options: list[Option] = []
        for name, targets in self.profiles.items():
            marker = " (ativo)" if name == self.current_profile else ""
            count_label = f"{len(targets)} host{'s' if len(targets) != 1 else ''}"
            options.append(Option(f"{name}{marker} — {count_label}", id=name))

        with Vertical(classes="modal-dialog"):
            yield Static("Selecionar Perfil", classes="modal-title")
            yield OptionList(*options, id="profile-list")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancelar", id="btn-cancel", variant="default")
                yield Button("Selecionar", id="btn-select", variant="primary")

    def on_mount(self) -> None:
        option_list = self.query_one("#profile-list", OptionList)
        names = list(self.profiles.keys())
        if self.current_profile in names:
            option_list.highlighted = names.index(self.current_profile)
        option_list.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option_id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-cancel":
            self.dismiss(None)
            return

        option_list = self.query_one("#profile-list", OptionList)
        idx = option_list.highlighted
        if idx is not None:
            option = option_list.get_option_at_index(idx)
            self.dismiss(option.id)
        else:
            self.dismiss(None)
