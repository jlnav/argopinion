"""Provider registry — import all providers here for discovery."""
from ._http import ProviderError
from .alcf import ALCF_API_BASE, ALCF_CLUSTERS, AlcfClusterProvider, AlcfProvider
from .argo import ARGO_STATIC_MODELS, ArgoProvider
from .asksage import ASKSAGE_API_BASE, ASKSAGE_VARIANTS, AskSageProvider, AskSageVariantProvider
from .base import ModelInfo, Provider, ProviderStatus

__all__ = [
    "ALCF_API_BASE",
    "ALCF_CLUSTERS",
    "ARGO_STATIC_MODELS",
    "ASKSAGE_API_BASE",
    "ASKSAGE_VARIANTS",
    "AlcfClusterProvider",
    "AlcfProvider",
    "ArgoProvider",
    "AskSageProvider",
    "AskSageVariantProvider",
    "ModelInfo",
    "Provider",
    "ProviderError",
    "ProviderStatus",
]
