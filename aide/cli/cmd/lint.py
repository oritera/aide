"""
Lint 命令 - 校验 Pattern 定义

校验 Pattern 定义文件的合法性，包括：
- YAML 语法
- 图结构
- 节点和边的有效性
"""

from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from intent_core import PatternParser, GraphValidator
from intent_core.utils.schema import validate_output_schema, schema_model_name, sanitize_model_name
from rich.syntax import Syntax

from .utils import show_header, save_output


console = Console()


def lint_command(
    graph_file: Path,
    verbose: bool = False,
    mermaid: bool = False,
    output: Path | None = None,
):
    """
    校验 Pattern 定义的合法性

    Args:
        graph_file: Pattern 定义文件路径
        verbose: 显示详细信息
    """
    try:
        show_header("Pattern Linter", "Validate Pattern Definition", console)

        console.print(f"[cyan]-> 校验文件: {graph_file}[/cyan]\n")

        # 解析图
        graph = PatternParser.parse_file(graph_file)
        console.print("[green]OK YAML 语法正确[/green]")

        # 验证结构
        errors = GraphValidator.validate(graph)
        if errors:
            console.print("\n[red]X 图结构验证失败:[/red]\n")
            for i, error in enumerate(errors, 1):
                console.print(f"  {i}. {error}")
            raise typer.Exit(1)

        console.print("[green]OK 图结构验证通过[/green]")

        _validate_node_schemas(graph)

        # 显示图信息与节点信息
        _show_graph_details(graph)
        _show_node_details(graph, verbose)

        console.print("\n[bold green]OK 校验完成，Pattern 定义合法[/bold green]\n")

        # Mermaid 可视化
        if mermaid:
            mermaid_text = graph.to_mermaid()
            if output:
                save_output(mermaid_text, output, console, "Mermaid 图")
            else:
                console.print("[bold]Mermaid 图:[/bold]\n")
                console.print(Syntax(mermaid_text, "mermaid", theme="monokai"))
                console.print()

    except Exception as e:
        console.print(f"\n[red]X 校验失败: {e}[/red]\n")
        raise typer.Exit(1)


def _show_graph_details(graph: any) -> None:
    """显示图的详细信息"""
    console.print("\n[bold]图信息:[/bold]\n")

    # 基本信息表格
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_row("[cyan]名称[/cyan]", graph.name)
    table.add_row("[cyan]描述[/cyan]", graph.description)
    table.add_row("[cyan]节点数[/cyan]", str(len(graph.nodes)))
    edge_count = sum(len(n.edges) for n in graph.nodes)
    table.add_row("[cyan]边数[/cyan]", str(edge_count))
    table.add_row(
        "[cyan]入口节点[/cyan]", f"{graph.entry_node.id} ({graph.entry_node.name})"
    )
    table.add_row("[cyan]出口节点数[/cyan]", str(len(graph.result_nodes)))
    console.print(table)


def _validate_node_schemas(graph: any) -> None:
    """Validate JSON Schema definitions for Pydantic model generation."""
    errors = []
    validated = []
    for node in graph.nodes:
        for schema_label, schema_or_ref in (("input", node.input), ("output", node.output)):
            if not schema_or_ref:
                continue
            schema = _resolve_schema(graph, schema_or_ref)
            if schema is None:
                errors.append(
                    f"节点 {node.id} ({node.name}) {schema_label} 引用了不存在的模型: {schema_or_ref}"
                )
                continue
            suffix = "Input" if schema_label == "input" else "Output"
            class_name = _schema_class_name(
                schema_or_ref,
                f"{sanitize_model_name(node.id)}_{suffix}",
            )
            valid, message = validate_output_schema(schema, class_name=class_name)
            if not valid:
                errors.append(
                    f"节点 {node.id} ({node.name}) {schema_label} schema 无法生成模型: {message}"
                )
                continue
            validated.append((node, schema_label, class_name))

    if errors:
        console.print("\n[red]X Schema 生成验证失败:[/red]\n")
        for i, error in enumerate(errors, 1):
            console.print(f"  {i}. {error}")
        raise typer.Exit(1)

    console.print("[green]OK Schema 生成验证通过[/green]")
    if validated:
        _show_validated_models(validated)


def _resolve_schema(graph: any, schema_or_ref: any):
    if isinstance(schema_or_ref, dict):
        return schema_or_ref
    if isinstance(schema_or_ref, str):
        return graph.get_model_schema(schema_or_ref) or graph.get_model(schema_or_ref)
    return None


def _schema_class_name(schema_or_ref: any, fallback: str) -> str:
    return schema_model_name(schema_or_ref, fallback)


def _show_validated_models(validated: list[tuple[object, str, str]]) -> None:
    console.print("\n[bold]Schema 模型:[/bold]\n")
    table = Table(show_header=True)
    table.add_column("节点", style="cyan")
    table.add_column("Schema", style="yellow")
    table.add_column("Model", style="green")
    for node, schema_label, class_name in validated:
        table.add_row(f"{node.id} ({node.name})", schema_label, class_name)
    console.print(table)


def _show_node_details(graph: any, verbose: bool) -> None:
    """显示节点列表与每个节点的边信息"""
    console.print("\n[bold]节点列表:[/bold]\n")
    node_table = Table(show_header=True)
    node_table.add_column("ID", style="cyan")
    node_table.add_column("名称", style="white")
    node_table.add_column("类型", style="yellow")
    node_table.add_column("出边数", style="magenta")
    if verbose:
        node_table.add_column("出边条件", style="green")
        node_table.add_column("输出Schema", style="white")

    for node in graph.nodes:
        edge_count = len(node.edges)
        if verbose:
            conditions = "; ".join(e.condition for e in node.edges) if node.edges else "-"
            has_schema = "yes" if node.output else "no"
            node_table.add_row(
                node.id,
                node.name,
                node.type.value,
                str(edge_count),
                conditions,
                has_schema,
            )
        else:
            node_table.add_row(node.id, node.name, node.type.value, str(edge_count))

    console.print(node_table)

