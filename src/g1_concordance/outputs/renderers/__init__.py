"""Pluggable §3A Ontology Build Pack vocabulary renderers."""

from g1_concordance.outputs.renderers.base import BuildPackRenderer, CanonicalBuildPack
from g1_concordance.outputs.renderers.databricks import DatabricksRenderer
from g1_concordance.outputs.renderers.fabric_iq import MicrosoftFabricIQRenderer

DEFAULT_RENDERERS: tuple[BuildPackRenderer, ...] = (
    MicrosoftFabricIQRenderer(),
    DatabricksRenderer(),
)

__all__ = [
    "BuildPackRenderer",
    "CanonicalBuildPack",
    "DEFAULT_RENDERERS",
    "DatabricksRenderer",
    "MicrosoftFabricIQRenderer",
]
