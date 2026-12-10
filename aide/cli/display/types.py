"""
Display Types - 渲染系统的类型定义

定义 VerboseLevel 等核心类型
"""

from enum import IntEnum


class VerboseLevel(IntEnum):
    """
    日志详细程度级别

    - QUIET (0): 只显示 FSM 执行流程（进度条 + 最终结果）
    - NORMAL (1): 显示节点的输入和输出（-v）
    - VERBOSE (2): 显示所有 AI 事件详情（-vv）
    """
    QUIET = 0
    NORMAL = 1
    VERBOSE = 2

    @classmethod
    def from_count(cls, count: int) -> 'VerboseLevel':
        """从 -v 计数转换为 VerboseLevel

        Args:
            count: -v 的数量（0, 1, 2）

        Returns:
            对应的 VerboseLevel
        """
        if count >= 2:
            return cls.VERBOSE
        elif count == 1:
            return cls.NORMAL
        else:
            return cls.QUIET
