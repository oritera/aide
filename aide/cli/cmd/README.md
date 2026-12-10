# APG CLI 命令拆分重构

## 📁 目录结构

```
apg/cli/cmd/
├── __init__.py      # 导出所有命令
├── utils.py         # 通用工具函数
├── run.py           # run 命令
├── lint.py          # lint 命令
├── graph.py         # graph 命令
├── review.py        # review 命令
└── config.py        # config 命令
```

## 🎯 重构目标

1. **✅ 命令解耦** - 每个命令独立文件，职责单一
2. **✅ 代码复用** - 抽象通用工具函数
3. **✅ 更易维护** - 模块化，易于扩展
4. **✅ 更清晰** - app.py 只作为入口注册

## 🏗️ 架构设计

### app.py - 入口文件
- **职责**: 命令注册和参数定义
- **大小**: ~180 行（原 700+ 行）
- **优势**: 清晰的命令列表，易于理解

```python
from apg.cli.cmd import (
    run_command,
    lint_command,
    graph_command,
    review_command,
    config_command,
)

@app.command()
def run(...):
    run_command(...)  # 委托给具体命令实现
```

### utils.py - 通用工具
提供所有命令共用的功能：

```python
# 任务描述处理
handle_task_description(task_description, console)  # -> IntentInput

# 显示相关
show_header(title, subtitle, console)
show_json_output(data, console, title)
save_output(data, output_path, console, file_type)

# 安全相关
mask_api_key(key)
```

### 各命令模块

#### run.py (~300 行)
- `run_command()` - 主执行函数
- `_show_graph_info()` - 显示图信息
- `_validate_graph()` - 验证图结构
- `_create_agent()` - 创建 Agent
- `_show_execution_result()` - 显示执行结果
- `_show_raise_error()` - 显示 Raise 异常
- `_show_system_error()` - 显示系统异常
- `_show_panic_error()` - 显示 Panic 异常

#### lint.py (~80 行)
- `lint_command()` - 主校验函数
- `_show_graph_details()` - 显示图详情

#### graph.py (~40 行)
- `graph_command()` - 生成 Mermaid 图

#### review.py (~180 行)
- `review_command()` - 主查看函数
- `_generate_json_report()` - JSON 报告
- `_generate_html_report()` - HTML 报告
- `_generate_text_report()` - 文本报告
- `_build_text_report()` - 构建文本
- `_build_html_report()` - 构建 HTML

#### config.py (~120 行)
- `config_command()` - 主配置函数
- `_init_config()` - 初始化配置
- `_show_config()` - 显示配置
- `_show_api_config()` - 显示 API 配置
- `_show_agent_config()` - 显示 Agent 配置
- `_show_runtime_config()` - 显示运行时配置

## 💡 改进点

### 1. 函数私有化
- 使用 `_` 前缀标记内部函数
- 清晰的公开/私有接口

### 2. 错误处理统一
```python
try:
    # 命令逻辑
except Exception as e:
    console.print(f"[red]✗ 失败: {e}[/red]")
    raise typer.Exit(1)
```

### 3. 功能抽象
将重复的显示逻辑抽象到 utils：
- `show_header()` - 统一的头部显示
- `show_json_output()` - JSON 输出
- `save_output()` - 文件保存

### 4. 单一职责
每个函数只做一件事：
- ✅ `_show_graph_info()` - 只显示图信息
- ✅ `_validate_graph()` - 只验证图
- ✅ `_create_agent()` - 只创建 Agent

## 📊 重构对比

| 项目 | 重构前 | 重构后 | 改进 |
|------|--------|--------|------|
| app.py 行数 | 710 | 179 | ↓ 75% |
| 命令文件数 | 1 | 6 | 模块化 |
| 函数复用 | 低 | 高 | utils.py |
| 可维护性 | 中 | 高 | 职责单一 |
| 扩展性 | 中 | 高 | 独立模块 |

## 🚀 使用方式

### 添加新命令

1. 在 `cmd/` 创建新文件 `new_cmd.py`
2. 实现命令函数：
```python
def new_command(arg1, arg2, ...):
    try:
        show_header("Title", "Subtitle", console)
        # 命令逻辑
    except Exception as e:
        console.print(f"[red]✗ 失败: {e}[/red]")
        raise typer.Exit(1)
```

3. 在 `__init__.py` 导出：
```python
from .new_cmd import new_command

__all__ = [..., "new_command"]
```

4. 在 `app.py` 注册：
```python
@app.command()
def new(...):
    new_command(...)
```

### 添加通用工具

在 `utils.py` 中添加：
```python
def new_util_function(args):
    """功能描述"""
    # 实现
```

## 🔧 CLI 库说明

### 为什么使用 Typer？

当前使用的是 **Typer**，它是基于 Click 的高级封装。

**Typer 的优势：**
1. **类型安全** - 原生支持类型注解
2. **自动补全** - 自动生成 shell 补全
3. **参数验证** - 基于类型自动验证
4. **更 Pythonic** - 使用装饰器和类型提示
5. **更简洁** - 减少样板代码

**与 Click 对比：**

```python
# Click
@click.command()
@click.option('--count', default=1, help='Number of greetings.')
@click.option('--name', prompt='Your name', help='The person to greet.')
def hello(count, name):
    for _ in range(count):
        click.echo(f'Hello {name}!')

# Typer (更简洁)
@app.command()
def hello(
    count: int = 1,
    name: str = typer.Option(..., prompt="Your name"),
):
    for _ in range(count):
        typer.echo(f'Hello {name}!')
```

**推荐保持 Typer**，因为：
- ✅ 已经很好地满足需求
- ✅ 类型安全更好
- ✅ 代码更简洁
- ✅ 基于 Click（生态成熟）

如果需要切换到 Click，只需修改 `app.py` 的装饰器语法即可，命令实现函数无需改动。

## 📝 总结

重构完成了以下改进：
1. ✅ 命令拆分到独立文件
2. ✅ 抽象通用工具函数
3. ✅ app.py 简化为入口
4. ✅ 代码更易维护和扩展
5. ✅ 不破坏现有命令行为

代码从 700+ 行的单文件，重构为 7 个模块化文件，每个文件职责清晰，易于维护和扩展。
