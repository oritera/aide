"""
Render - event to renderable conversion.
"""

from __future__ import annotations

from typing import Any, List, Optional
from collections.abc import Mapping, Sequence
import io

from rich.console import Console, RenderableType
from rich.text import Text
from rich.tree import Tree
from rich.table import Table
from pydantic import BaseModel

from . import components
from mtp.infra import registry
from intent_core import SubGraph, Node


class Renderer:
    """Render event payloads into Rich renderables."""

    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console(file=io.StringIO())

    def tool_call(self, tool_name: str, args: dict[str, Any]) -> RenderableType:
        request = self._rebuild_request(tool_name, args)
        if isinstance(args, dict) and ("code" in args or "raw" in args):
            return self._render_code_tool_call(args)
        if tool_name == "python_exec":
            return self._render_meta_tooling_call(args)
        return Text(repr(request))

    def tool_result(self, tool_name: str, result: Any) -> RenderableType:
        if tool_name == "python_exec":
            return self._render_meta_tooling_result(result)
        return self._render_generic_result(result)

    def execution_chain(
        self,
        execution_path: List[str],
        node_responses: dict[str, Any],
        graph: Optional[SubGraph] = None,
    ) -> RenderableType:
        if not execution_path:
            return Text("[yellow]没有执行记录[/yellow]")

        tree = Tree(
            "[bold cyan]执行链路[/bold cyan]",
            guide_style="dim",
        )

        for idx, node_id in enumerate(execution_path, 1):
            node = self._resolve_node(graph, node_id)
            agent_response = node_responses.get(node_id)
            if agent_response is None:
                tree.add(Text(f"{idx}. {node_id} (no response)", style="dim"))
                continue
            node_name = node.name if node else node_id
            node_type = node.type.value if node else "node"
            self._render_apg_node(tree, idx, node_name, node_type, agent_response)

        return tree

    def summary(self, success: bool, execution_path: List[str], step_count: int) -> RenderableType:
        status_text = "[green]OK 成功[/green]" if success else "[red]X 失败[/red]"
        summary_table = Table(
            title="[bold]执行摘要[/bold]",
            show_header=False,
            box=None,
            padding=(0, 2),
        )
        summary_table.add_row("[cyan]状态[/cyan]", status_text)
        summary_table.add_row(
            "[cyan]执行路径[/cyan]",
            " -> ".join(execution_path) if execution_path else "N/A",
        )
        summary_table.add_row("[cyan]执行步数[/cyan]", str(step_count))
        return summary_table

    def _render_meta_tooling_call(self, args: dict[str, Any]) -> RenderableType:
        return self._render_code_tool_call(args)

    def _render_code_tool_call(self, args: dict[str, Any]) -> RenderableType:
        if not isinstance(args, dict):
            return Text(repr(args))

        code = args.get("code", "")
        timeout = args.get("timeout")
        raw = args.get("raw")
        if not code and isinstance(raw, str):
            code = raw

        renderables: list[RenderableType] = []

        if timeout is not None:
            renderables.append(
                components.make_labeled_text("timeout: ", str(timeout), label_style="bold cyan")
            )

        if not code:
            renderables.append(Text("(no code)", style="dim"))
            return components.make_group(*renderables) if renderables else Text("(no code)", style="dim")

        syntax = components.make_code_block(self.console, code)
        code_width = getattr(syntax, "code_width", None) or getattr(self.console, "width", 100) or 100

        temp_console = Console(
            record=True,
            file=io.StringIO(),
            force_terminal=True,
            color_system=self.console.color_system or "truecolor",
            width=code_width + 4,
        )
        temp_console.print(syntax)
        rendered_text = temp_console.export_text(clear=False, styles=True)
        trimmed_text = "\n".join(line.rstrip() for line in rendered_text.splitlines())
        renderables.append(Text.from_ansi(trimmed_text))
        return components.make_group(*renderables) if renderables else Text.from_ansi(trimmed_text)


    def _render_meta_tooling_result(self, result: Any) -> RenderableType:
        from mtp.runtime import BlockingOutput as MetaToolingResponse

        if not isinstance(result, MetaToolingResponse):
            return self._render_generic_result(result)

        exec_result: MetaToolingResponse = result
        components_list: list[RenderableType] = []

        if exec_result.traceback is not None:
            components_list.append(components.make_labeled_text("[Error]", "", label_style="bold red"))
            if exec_result.traceback:
                components_list.extend(
                    [
                        Text(),
                        components.make_labeled_text("[Traceback]", "", label_style="bold red"),
                        Text(exec_result.traceback.to_string(), style="red"),
                    ]
                )
            return components.make_group(*components_list) if components_list else Text("(no output)", style="dim")

        if exec_result.stdout and exec_result.stdout.strip():
            components_list.extend(
                [
                    components.make_labeled_text("[stdout]", "", label_style="bold green"),
                    Text(exec_result.stdout.strip()),
                ]
            )

        if exec_result.stderr and exec_result.stderr.strip():
            if components_list:
                components_list.append(Text())
            components_list.extend(
                [
                    components.make_labeled_text("[stderr]", "", label_style="bold yellow"),
                    Text(exec_result.stderr.strip()),
                ]
            )

        if exec_result.result is not None:
            if components_list:
                components_list.append(Text())
            components_list.append(components.make_labeled_text("[result]", "", label_style="bold cyan"))
            components_list.append(self._render_result_value(exec_result.result))

        return components.make_group(*components_list) if components_list else Text("(no output)", style="dim")

    def _render_result_value(self, value: Any) -> RenderableType:
        if isinstance(value, Mapping) or isinstance(value, list):
            return components.make_json_block(value)
        return Text(str(value), style="cyan")

    def _render_generic_result(self, result: Any) -> RenderableType:
        if isinstance(result, BaseModel):
            if result.__class__.__repr__ is not BaseModel.__repr__:
                return Text(repr(result))
            return components.make_json_block(result.model_dump())
        if isinstance(result, Mapping):
            return components.make_json_block(dict(result))
        if isinstance(result, list):
            return components.make_json_block(result)
        if isinstance(result, Sequence) and not isinstance(result, (str, bytes, bytearray)):
            return components.make_json_block(list(result))
        return Text(repr(result))

    def _rebuild_request(self, tool_name: str, args: dict[str, Any]) -> BaseModel | dict[str, Any]:
        # 从 MTP registry 获取工具元数据
        tool_meta = None
        for ns_name in registry.list_namespaces():
            ns = registry.get_namespace(ns_name)
            if ns:
                if tool_name in ns.tools:
                    tool_meta = ns.tools[tool_name]
                    break
                for ts in ns.toolsets.values():
                    if tool_name in ts.tools:
                        tool_meta = ts.tools[tool_name]
                        break
        if tool_meta is None:
            return args
        try:
            return tool_meta.request_type(**args)
        except Exception:
            return args

    def _resolve_node(self, graph: Optional[SubGraph], node_id: str) -> Optional[Node]:
        if graph is None:
            return None
        return graph.get_node_by_id(node_id)

    def _render_apg_node(
        self,
        tree: Tree,
        idx: int,
        node_name: str,
        node_type: str,
        agent_response: Any,
    ) -> None:
        status_icon = "OK" if not agent_response.error else "X"
        status_color = "green" if not agent_response.error else "red"

        node_branch = tree.add(
            Text.assemble(
                (f"{idx}. ", "dim"),
                (f"{status_icon} ", status_color),
                (node_name, "bold green"),
                (" (", "dim"),
                (node_type, "yellow"),
                (")", "dim"),
            )
        )

        if agent_response.message:
            message_branch = node_branch.add(Text("- Message", style="bold blue"))
            message_branch.add(Text(agent_response.message, style="dim italic"))

        if agent_response.data:
            data_branch = node_branch.add(Text("- Output", style="bold magenta"))
            if isinstance(agent_response.data, dict):
                for key, value in agent_response.data.items():
                    data_branch.add(Text.assemble((f"{key}: ", "cyan"), (str(value), "white")))
            else:
                data_branch.add(Text(str(agent_response.data), style="white"))

