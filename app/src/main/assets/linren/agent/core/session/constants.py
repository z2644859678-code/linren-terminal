# -*- coding: utf-8 -*-
"""Turn / agent-loop constants (RikkaHub-aligned semantics for LinRen)."""

STATE_RUNNING = "RUNNING"
STATE_WAITING = "WAITING_INPUT"       # pending tool approval
STATE_QUESTION = "WAITING_ANSWER"    # pending ask_user answers
STATE_DONE = "DONE"
STATE_FAILED = "FAILED"
STATE_CANCELLED = "CANCELLED"
TERMINAL_STATES = (STATE_DONE, STATE_FAILED, STATE_CANCELLED)

# max upstream model calls per turn (AgentRequest.maxSteps analogue)
# 默认 40 轮；设置「上限与预算」可调 4~1000（按用户设置生效，不做固定轮次截断）
MAX_TOOL_ROUNDS = 40
MAX_TOOL_ROUNDS_CAP = 1000
# 单任务工具/命令调用总次数：默认 80，设置「上限与预算」可调 10~2000
MAX_TOOL_STEPS = 80
MAX_TOOL_STEPS_CAP = 2000

ASK_USER_TOOL_NAME = "ask_user"

FINISH_REASON_COMPLETED = "completed"
FINISH_REASON_STEP_LIMIT = "step_limit"
FINISH_REASON_CANCELLED = "cancelled"
FINISH_REASON_AWAITING_APPROVAL = "awaiting_approval"
FINISH_REASON_AWAITING_ANSWER = "awaiting_answer"
FINISH_REASON_FAILED = "failed"

# 单次终端 script 内部命令上限（与模型 Episode 分离；设置区可调）
MAX_INTERNAL_SHELL_STEPS = 50
MIN_INTERNAL_SHELL_STEPS = 5
MAX_INTERNAL_SHELL_STEPS_CAP = 200
