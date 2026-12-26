"""SNMP 撈取要用到的引擎和各項目的 collector。"""
from __future__ import annotations

import logging
from typing import Any

from app.core.config import settings
from app.snmp.collector_base import BaseSnmpCollector
from app.snmp.engine import SnmpEngineConfig

logger = logging.getLogger(__name__)

def _build_collector_map() -> dict[str, BaseSnmpCollector]:
    """Build registry of api_name -> SNMP collector instances."""
    from app.snmp.collectors.arp_table import ArpTableCollector
    from app.snmp.collectors.channel_group import ChannelGroupCollector
    from app.snmp.collectors.error_count import ErrorCountCollector
    from app.snmp.collectors.fan import FanCollector
    from app.snmp.collectors.interface_status import InterfaceStatusCollector
    from app.snmp.collectors.mac_table import MacTableCollector
    from app.snmp.collectors.neighbor_cdp import NeighborCdpCollector
    from app.snmp.collectors.neighbor_lldp import NeighborLldpCollector
    from app.snmp.collectors.power import PowerCollector
    from app.snmp.collectors.transceiver import TransceiverCollector
    from app.snmp.collectors.version import VersionCollector

    collectors: list[BaseSnmpCollector] = [
        FanCollector(),
        PowerCollector(),
        VersionCollector(),
        TransceiverCollector(),
        ErrorCountCollector(),
        ChannelGroupCollector(),
        NeighborLldpCollector(),
        NeighborCdpCollector(),
        MacTableCollector(),
        ArpTableCollector(),
        InterfaceStatusCollector(),
    ]
    return {c.api_name: c for c in collectors}


class SnmpCollectionService:
    """
    SNMP collection service.

    Holds the SNMP engine and the per-item collectors.
    """

    def __init__(self) -> None:
        engine_config = SnmpEngineConfig(
            max_repetitions=settings.snmp_max_repetitions,
            walk_timeout=settings.snmp_walk_timeout,
        )
        if settings.snmp_mock:
            from app.snmp.mock_engine import MockSnmpEngine
            self._engine: Any = MockSnmpEngine()
            logger.info("SNMP collection using MOCK engine (no real devices)")
        elif getattr(settings, "snmp_engine", "subprocess") == "subprocess":
            from app.snmp.subprocess_engine import SubprocessSnmpEngine
            self._engine = SubprocessSnmpEngine(config=engine_config)
            logger.info("SNMP collection using SUBPROCESS engine (net-snmp CLI)")
        else:
            from app.snmp.engine import AsyncSnmpEngine
            self._engine = AsyncSnmpEngine(config=engine_config)
            logger.info("SNMP collection using PYSNMP engine (legacy)")
        self._collectors = _build_collector_map()

    @property
    def engine(self) -> Any:
        """The SNMP engine (mock / subprocess / pysnmp per settings)."""
        return self._engine

    @property
    def collectors(self) -> dict[str, BaseSnmpCollector]:
        """api_name -> SNMP collector."""
        return self._collectors


# Singleton
_service: SnmpCollectionService | None = None


def get_snmp_collection_service() -> SnmpCollectionService:
    """Get or create SnmpCollectionService instance."""
    global _service
    if _service is None:
        _service = SnmpCollectionService()
    return _service


def reset_snmp_collection_service() -> None:
    """Discard singleton so next call creates a fresh engine."""
    global _service
    _service = None
    logger.info("SNMP collection service singleton reset")
