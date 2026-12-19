"""
構造化ユーザーモデル。正本は memories。
"""

from __future__ import annotations

from typing import Any


def _default_model() -> dict[str, Any]:
    return {
        "identity": {
            "name": "",
            "role": "",
            "timezone": "Asia/Tokyo",
            "language": "ja",
        },
        "goals": {"short_term": [], "long_term": []},
        "domains": [],
        "patterns": {
            "active_hours": "10:00-23:00",
            "communication_style": "casual_japanese",
            "preferred_response_length": "concise",
            "interruption_tolerance": "low",
        },
        "knowledge_graph": {"nodes": [], "edges": []},
    }


def load() -> dict[str, Any]:
    from ancilla_bot.heartbeat.db import list_memories
    from ancilla_bot.memory.store import memories_to_personal_model

    return memories_to_personal_model(list_memories(durable_only=True))
