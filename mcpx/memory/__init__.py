"""Universal Memory Engine package."""

from mcpx.memory.context_builder import ContextBuilder, ContextPackage
from mcpx.memory.embeddings import (
    EmbeddingProvider,
    LocalHashEmbeddingProvider,
    cosine_similarity,
)
from mcpx.memory.manager import MemoryManager
from mcpx.memory.retrieval import HybridRetriever, ScoredMemory
from mcpx.memory.summarizer import ConversationSummarizer

__all__ = [
    "ContextBuilder",
    "ContextPackage",
    "ConversationSummarizer",
    "EmbeddingProvider",
    "HybridRetriever",
    "LocalHashEmbeddingProvider",
    "MemoryManager",
    "ScoredMemory",
    "cosine_similarity",
]
