"""V3 可插拔学科规则包入口。"""
from __future__ import annotations

from .base import DomainPack, DomainRegistry
from .biomed_stats import BiomedStatsPack
from .chem_materials import ChemMaterialsPack
from .ml_simulation import MLSimulationPack

DOMAIN_REGISTRY = DomainRegistry()
DOMAIN_REGISTRY.register(MLSimulationPack())
DOMAIN_REGISTRY.register(ChemMaterialsPack())
DOMAIN_REGISTRY.register(BiomedStatsPack())

__all__ = [
    "DOMAIN_REGISTRY",
    "DomainPack",
    "DomainRegistry",
    "MLSimulationPack",
    "ChemMaterialsPack",
    "BiomedStatsPack",
]
