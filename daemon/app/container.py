"""Process-wide wiring: one object holds every service the routers need."""
from __future__ import annotations

from typing import Any, Optional

from .adapters.registry import AdapterRegistry
from .audit import AuditLog
from .config import ConfigStore
from .services.bridge_engine import BridgeEngine
from .services.jme_proxy import JmeProxy
from .services.model_registry import ModelRegistry
from .services.pairing import PairingService
from .sysinfo import platform_label, platform_name, runtime_info


class DesktopApp:
    """Service container stored on ``app.state.desktop``."""

    def __init__(
        self,
        store: Optional[ConfigStore] = None,
        *,
        registry: Optional[AdapterRegistry] = None,
        jme_transport: Any = None,
    ) -> None:
        self.store = store or ConfigStore()
        self.audit = AuditLog(self.store.audit_path)
        self.registry = registry or AdapterRegistry()
        self.jme = JmeProxy(self.store, transport=jme_transport)
        self.models = ModelRegistry(self.store)
        self.engine = BridgeEngine(self.store, self.registry, audit=self.audit)
        self.pairing = PairingService(audit=self.audit)

    # ------------------------------------------------------------------ helpers
    @property
    def config(self):
        return self.store.config

    def helath_snapshot(self) -> dict:  # pragma: no cover - alias safety net
        return self.health_snapshot()

    def health_snapshot(self) -> dict:
        from . import __version__

        apps = self.registry.discover()
        return {
            "status": "ok",
            "version": __version__,
            "platform": platform_name(),
            "platform_label": platform_label(),
            "runtime": runtime_info(),
            "node_id": self.store.config.node_id,
            "device_name": self.store.config.device_name,
            "jme_connected": bool(self.jme.ping()),
            "cc_switch_available": self.cc_switch_available(),
            "detected_apps": [
                {
                    "name": info.name,
                    "label": info.label,
                    "available": info.available,
                    "version": info.version,
                    "status": info.status,
                }
                for info in apps
            ],
            "listen": {
                "host": self.store.config.listen_host,
                "port": self.store.config.listen_port,
            },
        }

    def cc_switch_available(self) -> bool:
        from .services.cc_switch import resolve_db_path

        path = resolve_db_path(self.store.config.cc_switch_db_path)
        try:
            return path.is_file()
        except OSError:
            return False

    def shutdown(self) -> None:
        try:
            self.engine.shutdown()
        except Exception:
            pass
