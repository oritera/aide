"""
Pattern 解析器

负责从YAML文件或字符串解析 Pattern 定义
"""

from __future__ import annotations

import yaml
from pathlib import Path

from intent_core.models.graph import SubGraph


class PatternParser:
    """Pattern 解析器"""

    @staticmethod
    def parse_file(file_path: str | Path) -> SubGraph:
        """
        从YAML文件解析SubGraph

        Args:
            file_path: YAML文件路径

        Returns:
            解析后的SubGraph对象

        Raises:
            FileNotFoundError: 文件不存在
            yaml.YAMLError: YAML格式错误
            pydantic.ValidationError: 数据验证错误
        """
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"Pattern 定义文件不存在: {file_path}")

        with open(file_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)

        graph = SubGraph(**data)
        graph.build_models()
        return graph

    @staticmethod
    def parse_string(yaml_str: str) -> SubGraph:
        """
        从YAML字符串解析SubGraph

        Args:
            yaml_str: YAML格式的字符串

        Returns:
            解析后的SubGraph对象

        Raises:
            yaml.YAMLError: YAML格式错误
            pydantic.ValidationError: 数据验证错误
        """
        data = yaml.safe_load(yaml_str)
        graph = SubGraph(**data)
        graph.build_models()
        return graph

    @staticmethod
    def save_to_file(graph: SubGraph, file_path: str | Path) -> None:
        """
        将SubGraph保存为YAML文件

        Args:
            graph: SubGraph对象
            file_path: 输出文件路径
        """
        file_path = Path(file_path)
        file_path.parent.mkdir(parents=True, exist_ok=True)

        # 使用model_dump导出为字典
        data = graph.model_dump(mode="json", by_alias=True)

        with open(file_path, "w", encoding="utf-8") as f:
            yaml.dump(
                data,
                f,
                default_flow_style=False,
                allow_unicode=True,
                sort_keys=False,
                indent=2,
            )
