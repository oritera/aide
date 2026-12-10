"""
APG命令行界面模块
"""

__all__ = ["main"]


def __getattr__(name: str):
    if name == "main":
        from aide.cli.app import main

        return main
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


