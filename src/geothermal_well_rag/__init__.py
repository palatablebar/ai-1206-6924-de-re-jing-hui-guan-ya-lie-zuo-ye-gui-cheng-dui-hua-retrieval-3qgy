"""Geothermal well reinjection and fracturing SOP conversational RAG package."""

from geothermal_well_rag.rag_orchestrator import GeothermalRagOrchestrator, resolve_project_root

__version__ = "0.1.0"

__all__ = [
    "GeothermalRagOrchestrator",
    "__version__",
    "resolve_project_root",
]
