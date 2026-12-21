"""ツールの宣言をグループごとに読み込む（importするだけでTOOL_REGISTRY等に登録される）。"""

from ancilla_bot.tools.defs import homelab, memory_state, search, tasks, time_timer_routine, tool_schema, workspace  # noqa: F401
from ancilla_bot.tools.defs.time_timer_routine import get_time  # noqa: F401
from ancilla_bot.tools.defs.workspace import load_skill  # noqa: F401
from ancilla_bot.tools.defs.memory_state import search_memory  # noqa: F401
