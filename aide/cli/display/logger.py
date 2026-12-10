"""
Display Logger - 统一的日志管理器

提供 important()、info()、debug() 三个级别，自动根据 VerboseLevel 过滤输出
"""

from typing import Any, Optional
from threading import RLock

from rich.console import Console, RenderableType

from aide.cli.display.types import VerboseLevel


class DisplayLogger:
    """
    Display Logger - 统一的日志管理器

    日志级别映射：
    - important() -> QUIET (默认，总是显示)
    - info() -> NORMAL (-v，显示详细信息)
    - debug() -> VERBOSE (-vv，显示调试信息)
    """

    def __init__(
        self,
        console: Console,
        verbose_level: VerboseLevel,
        print_lock: Optional[object] = None,
    ):
        """
        初始化 DisplayLogger

        Args:
            console: Rich Console 实例
            verbose_level: 详细输出级别
        """
        self.console = console
        self.verbose_level = verbose_level
        self._print_lock = print_lock

    def _safe_print(self, renderable: RenderableType | str, **kwargs: Any) -> None:
        if self._print_lock:
            with self._print_lock:
                self.console.print(renderable, **kwargs)
                self.console.file.flush()
        else:
            self.console.print(renderable, **kwargs)
            self.console.file.flush()

    def important(self, renderable: RenderableType | str, **kwargs: Any) -> None:
        """
        重要信息 - 总是显示（对应默认级别）

        Args:
            renderable: 要显示的内容
            **kwargs: 传递给 console.print 的其他参数
        """
        self._safe_print(renderable, **kwargs)

    def info(self, renderable: RenderableType | str, **kwargs: Any) -> None:
        """
        详细信息 - 需要 -v 级别才显示

        Args:
            renderable: 要显示的内容
            **kwargs: 传递给 console.print 的其他参数
        """
        if self.verbose_level >= VerboseLevel.NORMAL:
            if isinstance(renderable, str) and "style" not in kwargs:
                kwargs["style"] = "dim"
            self._safe_print(renderable, **kwargs)

    def debug(self, renderable: RenderableType | str, **kwargs: Any) -> None:
        """
        调试信息 - 需要 -vv 级别才显示

        Args:
            renderable: 要显示的内容
            **kwargs: 传递给 console.print 的其他参数
        """
        if self.verbose_level >= VerboseLevel.VERBOSE:
            if isinstance(renderable, str) and "style" not in kwargs:
                kwargs["style"] = "dim italic"
            self._safe_print(renderable, **kwargs)

    def log(
        self,
        level: VerboseLevel,
        renderable: RenderableType | str,
        **kwargs: Any
    ) -> None:
        """
        通用日志方法 - 根据级别决定是否显示

        Args:
            level: 要求的最小 VerboseLevel
            renderable: 要显示的内容
            **kwargs: 传递给 console.print 的其他参数
        """
        if self.verbose_level >= level:
            if isinstance(renderable, str) and "style" not in kwargs:
                if level == VerboseLevel.NORMAL:
                    kwargs["style"] = "dim"
                elif level == VerboseLevel.VERBOSE:
                    kwargs["style"] = "dim italic"
            self._safe_print(renderable, **kwargs)


