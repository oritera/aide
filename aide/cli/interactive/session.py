"""
交互式会话管理器

负责处理用户输入和与Claude Code的交互，支持实时消息注入
"""

import asyncio
from typing import Optional, Any
from enum import Enum
from rich.console import Console
from rich.prompt import Prompt
from rich.panel import Panel
from rich.table import Table


class InteractiveCommand(Enum):
    """交互式命令"""
    CONTINUE = "continue"
    SKIP = "skip"
    INJECT = "inject"  # 注入消息到Claude
    INSPECT = "inspect"
    QUIT = "quit"
    HELP = "help"


class InteractiveSession:
    """交互式会话管理器，支持向Claude SDK注入消息"""

    def __init__(
        self,
        console: Optional[Console] = None,
        claude_agent: Optional[Any] = None,
        input_channel: Optional[Any] = None,
    ):
        """
        初始化交互式会话

        Args:
            console: Rich Console实例
            claude_agent: Claude SDK Agent实例
            input_channel: InputChannel实例（优先使用事件通道注入）
        """
        self.console = console or Console()
        self.claude_agent = claude_agent
        self.input_channel = input_channel
        self.context: dict = {}
        self.message_history: list[dict] = []
    
    def show_welcome(self) -> None:
        """显示欢迎信息"""
        welcome_text = """
[bold cyan]🚀 APG交互式执行模式[/bold cyan]

在APG执行过程中，您可以：
  - 输入 [green]continue[/green] 或 [green]c[/green] - 继续执行
  - 输入 [yellow]skip[/yellow] 或 [yellow]s[/yellow] - 跳过当前节点
  - 输入 [magenta]inject <message>[/magenta] - 向Claude注入消息
  - 输入 [blue]inspect[/blue] 或 [blue]i[/blue] - 查看当前上下文
  - 输入 [red]quit[/red] 或 [red]q[/red] - 退出执行
  - 输入 [cyan]help[/cyan] 或 [cyan]h[/cyan] - 显示帮助

[bold yellow]💡 提示：[/bold yellow]
使用 [magenta]inject[/magenta] 命令可以在Claude执行过程中随时添加指导信息！
        """
        self.console.print(Panel(welcome_text, border_style="cyan"))
    
    def show_help(self) -> None:
        """显示帮助信息"""
        table = Table(title="📚 可用命令", show_header=True, header_style="bold magenta")
        table.add_column("命令", style="cyan", width=20)
        table.add_column("简写", style="green", width=8)
        table.add_column("说明", style="white")
        
        table.add_row("continue", "c", "继续执行下一个节点")
        table.add_row("skip", "s", "跳过当前节点（如果可能）")
        table.add_row("inject <message>", "", "向Claude注入用户消息")
        table.add_row("inspect", "i", "查看当前执行上下文")
        table.add_row("quit", "q", "退出APG执行")
        table.add_row("help", "h", "显示此帮助信息")
        
        self.console.print(table)
    
    def wait_for_action(self, node_info: dict) -> tuple[InteractiveCommand, Optional[str]]:
        """
        等待用户操作
        
        Args:
            node_info: 节点信息
        
        Returns:
            (命令, 参数)元组
        """
        # 显示节点信息
        self.console.print()
        self.console.print(Panel(
            f"[bold]节点: {node_info.get('name', 'Unknown')}[/bold]\n"
            f"ID: {node_info.get('id', 'Unknown')}\n"
            f"类型: {node_info.get('type', 'Unknown')}",
            title="[cyan]⏸️  准备执行[/cyan]",
            border_style="cyan"
        ))
        
        while True:
            try:
                # 获取用户输入
                user_input = Prompt.ask(
                    "[bold cyan]AIDE>[/bold cyan]",
                    default="c"
                ).strip()
                
                if not user_input:
                    continue
                
                # 解析命令
                parts = user_input.split(maxsplit=1)
                command = parts[0].lower()
                argument = parts[1] if len(parts) > 1 else None
                
                # 处理简写
                command_map = {
                    "c": InteractiveCommand.CONTINUE,
                    "continue": InteractiveCommand.CONTINUE,
                    "s": InteractiveCommand.SKIP,
                    "skip": InteractiveCommand.SKIP,
                    "inject": InteractiveCommand.INJECT,
                    "i": InteractiveCommand.INSPECT,
                    "inspect": InteractiveCommand.INSPECT,
                    "q": InteractiveCommand.QUIT,
                    "quit": InteractiveCommand.QUIT,
                    "h": InteractiveCommand.HELP,
                    "help": InteractiveCommand.HELP,
                }
                
                if command in command_map:
                    cmd = command_map[command]
                    
                    # 处理特殊命令
                    if cmd == InteractiveCommand.HELP:
                        self.show_help()
                        continue
                    elif cmd == InteractiveCommand.INSPECT:
                        self._show_context()
                        continue
                    elif cmd == InteractiveCommand.INJECT:
                        if not argument:
                            self.console.print("[red]错误: inject命令需要消息内容[/red]")
                            continue
                        # 注入消息到Claude
                        self._inject_message(argument)
                        continue
                    
                    # 返回命令
                    return cmd, argument
                else:
                    self.console.print(f"[red]未知命令: {command}[/red]")
                    self.console.print("输入 [cyan]help[/cyan] 查看可用命令")
                    
            except KeyboardInterrupt:
                self.console.print("\n[yellow]使用 'quit' 命令退出[/yellow]")
                continue
            except Exception as e:
                self.console.print(f"[red]错误: {e}[/red]")
                continue
    
    def _show_context(self) -> None:
        """显示当前上下文"""
        if not self.context:
            self.console.print("[yellow]当前上下文为空[/yellow]")
            return
        
        table = Table(title="📊 执行上下文", show_header=True, header_style="bold blue")
        table.add_column("变量", style="cyan")
        table.add_column("值", style="white")
        
        for key, value in self.context.items():
            # 截断长值
            value_str = str(value)
            if len(value_str) > 100:
                value_str = value_str[:97] + "..."
            table.add_row(key, value_str)
        
        self.console.print(table)
    
    def _inject_message(self, message: str) -> None:
        """
        向Claude注入消息

        优先使用 InputChannel（事件通道），回退到直接 agent 注入。

        Args:
            message: 要注入的消息
        """
        # 记录消息
        self.message_history.append({
            "role": "user",
            "content": message
        })

        # 显示注入的消息
        self.console.print(Panel(
            message,
            title="[magenta]💬 注入消息[/magenta]",
            border_style="magenta"
        ))

        # 优先使用 InputChannel
        if self.input_channel is not None:
            try:
                from intent_core.models.event import UserInputEvent
                self.input_channel.submit(UserInputEvent(
                    content=message,
                    source="cli",
                ))
                self.console.print("[green]OK 消息已提交到输入通道[/green]")
                return
            except Exception as e:
                self.console.print(f"[yellow]InputChannel 提交失败，回退到直接注入: {e}[/yellow]")

        # 回退：直接注入到 claude_agent
        if not self.claude_agent:
            self.console.print("[red]错误: 当前Agent不支持消息注入[/red]")
            return

        try:
            try:
                loop = asyncio.get_event_loop()
            except RuntimeError:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)

            loop.run_until_complete(self.claude_agent.inject_message(message))
            self.console.print("[green]OK 消息已注入[/green]")
        except Exception as e:
            self.console.print(f"[red]注入失败: {e}[/red]")
    
    def update_context(self, context: dict) -> None:
        """
        更新上下文
        
        Args:
            context: 新的上下文数据
        """
        self.context.update(context)
