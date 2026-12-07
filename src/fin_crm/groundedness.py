"""Deterministic groundedness scoring — no LLM judge, fully offline-testable.

Score = fraction of content tokens in the draft that appear in the provided
context (customer record + interactions). Filler words excluded. A draft that
invents facts (numbers, names, products not in context) scores low and the
API refuses to serve it. Same discipline as llm-eval-harness, embedded as a
serving-time gate instead of an offline report.
"""
import re

_TOKEN = re.compile(r"[^\W\d_]+|\d+(?:[.,]\d+)*", re.UNICODE)
_STOP = frozenset(
    ["a", "an", "the", "and", "or", "but", "if", "then", "than", "that", "this", "these", "those", "is", "are", "was", "were", "be", "been", "am", "do", "does", "did", "have", "has", "had", "will", "would", "shall", "should", "can", "could", "may", "might", "must", "i", "you", "he", "she", "it", "we", "they", "me", "him", "her", "us", "them", "my", "your", "his", "its", "our", "their", "of", "in", "on", "at", "to", "for", "from", "with", "about", "as", "by", "not", "no", "so", "too", "very", "just", "dear", "hi", "hello", "regards", "sincerely", "thanks", "thank", "please", "let", "know", "feel", "free", "reach", "out", "best"]
)


def content_tokens(text: str) -> list[str]:
    return [t for t in (m.group(0).casefold() for m in _TOKEN.finditer(text)) if t not in _STOP]


def groundedness(draft: str, context: str) -> float:
    """Fraction of draft content tokens present in context. Empty draft -> 0."""
    draft_tokens = content_tokens(draft)
    if not draft_tokens:
        return 0.0
    ctx = set(content_tokens(context))
    return sum(1 for t in draft_tokens if t in ctx) / len(draft_tokens)