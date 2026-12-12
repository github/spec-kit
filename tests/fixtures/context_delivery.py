"""Test-only context delivery adapter; it is not a built-in integration."""

import json
import os

from specify_cli.events import InstalledEventHandler, _parse_dispatcher_command
from specify_cli.integrations.base import MarkdownIntegration


class FakeContextIntegration(MarkdownIntegration):
    key = "fake-context"
    config = {"name": "Fake Context", "folder": ".fake", "commands_subdir": "commands",
              "install_url": "https://example.com", "requires_cli": False}
    registrar_config = {"dir": ".fake/commands", "format": "markdown", "args": "$ARGUMENTS", "extension": ".md"}
    invoke_separator = "-"
    CANONICAL_TO_NATIVE = {"session_start": "sessionStart"}
    events_config_file = ".fake/hooks.json"
    events_format = "copilot-json"
    events_context_envelope = {"session_start": "additionalContext"}
    context_delivery_events = frozenset({"session_start"})

    def build_exec_args(self, prompt, **kwargs):
        return [self.key, "-p", prompt]

    def installed_event_handlers(self, project_root):
        try:
            native = json.loads((project_root / self.events_config_file).read_text(encoding="utf-8"))
            entries = native["hooks"]["sessionStart"]
            if not isinstance(entries, list):
                return {}
            handlers = []
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("__speckit_event__") is not True:
                    continue
                command = entry.get("powershell" if os.name == "nt" else "bash")
                if not isinstance(command, str):
                    continue
                parsed = _parse_dispatcher_command(
                    command,
                    self,
                    project_root,
                    target_os="windows" if os.name == "nt" else "posix",
                )
                if parsed and parsed[1:] == ("session_start", "additionalContext"):
                    handlers.append(InstalledEventHandler(parsed[0], True))
            return {"session_start": handlers}
        except (OSError, UnicodeError, ValueError, KeyError, TypeError):
            return {}
