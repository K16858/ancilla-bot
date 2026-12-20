"""ツールの宣言をグループごとに読み込む（importするだけでTOOL_REGISTRY等に登録される）。"""

from ancilla_bot.tools.defs import homelab, search, time_timer_routine, workspace  # noqa: F401
from ancilla_bot.tools.defs.time_timer_routine import get_time  # noqa: F401
from ancilla_bot.tools.defs.workspace import load_skill  # noqa: F401
