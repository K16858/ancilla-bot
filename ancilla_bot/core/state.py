"""常駐サービスがスレッド間で共有する可変状態。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class CoreState:
    # Fast Heartbeat 用の直近日付（YYYY-MM-DD）。プロセス内でのみ保持する。
    last_heartbeat_date: str | None = None
    # Idle Reflection: 最終ユーザー入力時刻・最終 reflection 実行時刻（epoch 秒）。
    last_user_input_time: float = field(default_factory=time.time)
    last_proactive_dt: datetime | None = None
    user_has_interacted: bool = False
    last_idle_reflection_time: float = 0.0
    # 常駐モードで管理するインメモリ会話履歴。WS/API/REPL 全経路で共有。
    # None のうちは未初期化（常駐モード未起動）。
    shared_history: list[dict[str, Any]] | None = None


STATE = CoreState()
