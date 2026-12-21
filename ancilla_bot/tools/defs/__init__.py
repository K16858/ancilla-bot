"""ツールの宣言をグループごとに読み込む（importするだけでTOOL_REGISTRY等に登録される）。"""

from ancilla_bot.packs import register_pack_tools

register_pack_tools()  # Pack（HomeLab など）のツールを先に登録する
from ancilla_bot.tools.defs import connectors, memory_state, search, tasks, time_timer_routine, tool_schema, workspace  # noqa: F401
from ancilla_bot.tools.defs.time_timer_routine import get_time  # noqa: F401
from ancilla_bot.tools.defs.workspace import load_skill  # noqa: F401
from ancilla_bot.tools.defs.memory_state import search_memory  # noqa: F401
