"""
APG Core Event System - 事件总线和事件流

支持发布-订阅模式，实现组件解耦

特性：
- 真正的异步并发发布
- 装饰器订阅支持
- 全局订阅（默认接收所有事件）
- 事件流（支持 async for 流式处理）
- 线程安全的跨线程通信（通过 ThreadSafeChannel）
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar, runtime_checkable
import asyncio
import logging

from intent_core.runtime.channel import ChannelClosed, ChannelFull, ThreadSafeChannel

logger = logging.getLogger(__name__)


# ============================================================================
# Type Definitions - 类型定义
# ============================================================================

# 事件类型变量（必须是 BaseModel 的子类）
EventT = TypeVar('EventT')

# 事件处理器类型：支持同步和异步两种形式
# - 同步: def handler(event: EventT) -> None
# - 异步: async def handler(event: EventT) -> None
EventHandler = Callable[[object], None] | Callable[[object], Awaitable[None]]


@dataclass(slots=True)
class _QueuedEvent:
    """Internal queue item with flush tracking metadata."""

    event: object
    tracked: bool = True


@runtime_checkable
class EventPublisher(Protocol):
    def publish(self, event: object, *, detached: bool = False) -> None: ...


@runtime_checkable
class EventBusLike(EventPublisher, Protocol):
    input_channel: "InputChannel | None"

    def create_input_channel(self, maxsize: int = 100) -> "InputChannel": ...
    def subscribe(self, event_type: type[object], handler: EventHandler) -> None: ...
    def unsubscribe(self, event_type: type[object], handler: EventHandler) -> None: ...
    def subscribe_all(self, handler: EventHandler) -> None: ...
    def unsubscribe_all(self, handler: EventHandler) -> None: ...
    async def flush(self, timeout: float = 5.0, poll_interval: float = 0.01) -> None: ...


# ============================================================================
# Input Channel - 反向输入通道
# ============================================================================

class InputChannel:
    """
    反向输入通道 - 允许外部源向运行时提交输入事件

    使用 ThreadSafeChannel 实现，天然支持跨线程提交和异步等待，
    无需手动管理 event loop 引用。

    特性：
    - 非阻塞提交（submit）— 线程安全
    - 非阻塞批量消费（drain）
    - 异步阻塞等待（wait_for_input）
    - 可启用/禁用
    """

    def __init__(self, maxsize: int = 100) -> None:
        self._channel: ThreadSafeChannel[object] = ThreadSafeChannel(maxsize=maxsize)
        self._enabled: bool = True

    @property
    def enabled(self) -> bool:
        return self._enabled

    def enable(self) -> None:
        self._enabled = True

    def disable(self) -> None:
        self._enabled = False

    def submit(self, event: object) -> None:
        """线程安全的非阻塞提交，可从任意线程调用"""
        if not self._enabled:
            return
        try:
            self._channel.put(event)
        except (ChannelFull, ChannelClosed):
            logger.warning("InputChannel dropping event: %s", type(event).__name__)

    def drain(self) -> list[object]:
        """非阻塞消费所有待处理的输入事件"""
        events: list[object] = []
        while True:
            item = self._channel.try_get()
            if item is None:
                break
            events.append(item)
        return events

    async def wait_for_input(self, timeout: float | None = None) -> object | None:
        """异步阻塞等待下一个输入事件"""
        if not self._enabled:
            return None
        try:
            if timeout is not None:
                return await asyncio.wait_for(self._channel.get(), timeout=timeout)
            return await self._channel.get()
        except (asyncio.TimeoutError, asyncio.CancelledError, ChannelClosed):
            return None

    def has_pending(self) -> bool:
        return len(self._channel) > 0

    def close(self) -> None:
        """线程安全关闭，唤醒所有等待者"""
        self._enabled = False
        self._channel.close()


# ============================================================================
# Event Bus - 事件总线
# ============================================================================

class EventBus:
    """
    事件总线

    实现发布-订阅模式，解耦组件之间的依赖

    使用 ThreadSafeChannel 作为内部队列，publish() 可从任意线程调用。
    无需手动管理 event loop 引用。

    特性：
    - 全局订阅：推荐使用全局订阅 + 手动过滤，而不是为每种事件类型单独注册
    - 真正的异步：使用 asyncio.gather 并发执行订阅者
    - 装饰器支持：使用 @event_bus.listen 装饰器简化注册
    - 线程安全：publish() 可从任意线程调用
    """

    def __init__(self, debug: bool = False) -> None:
        """初始化事件总线"""
        # 事件类型 -> 订阅者列表
        self._subscribers: dict[type[object], list[EventHandler]] = {}

        # DIAGNOSTIC counters (cheap: plain ints, no locks)
        self._dbg_published: int = 0
        self._dbg_handled: int = 0
        self._dbg_last_published_type: str = ""
        self._dbg_last_handled_type: str = ""
        self._dbg_last_published_at: float = 0.0
        self._dbg_last_handled_at: float = 0.0
        self._dbg_in_handler: str = ""  # name of currently-running handler (for stall detection)

        # 全局订阅者（接收所有事件）- 推荐使用这种方式
        self._global_subscribers: list[EventHandler] = []

        # 事件通道：线程安全，保证按发布顺序处理事件
        self._channel: ThreadSafeChannel[_QueuedEvent] = ThreadSafeChannel()

        # 后台处理任务
        self._processor_task: asyncio.Task | None = None
        self._processor_loop: asyncio.AbstractEventLoop | None = None
        self._attached_loop: asyncio.AbstractEventLoop | None = None
        self._handling_event: bool = False
        self._tracked_queued: int = 0
        self._tracked_inflight: int = 0
        self._debug: bool = debug

        # 反向输入通道（opt-in）
        self._input_channel: InputChannel | None = None

    def attach(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Bind an event loop and eagerly start the processor.

        Call this once from an async entry point (e.g. after ``asyncio.run()``
        starts) to guarantee the processor is ready before any publish().
        If *loop* is ``None``, the current running loop is used.
        """
        if loop is None:
            loop = asyncio.get_running_loop()
        self._attached_loop = loop
        if self._processor_task is None or self._processor_task.done():
            self._start_processor(loop)

    def subscribe(
        self,
        event_type: type[object],
        handler: EventHandler
    ) -> None:
        """
        订阅特定类型的事件

        Args:
            event_type: 事件类型（Pydantic Model 类）
            handler: 事件处理函数（支持同步/异步）
        """
        if event_type not in self._subscribers:
            self._subscribers[event_type] = []

        self._subscribers[event_type].append(handler)

    def subscribe_all(self, handler: EventHandler) -> None:
        """
        订阅所有事件（全局订阅者）- 推荐使用

        Args:
            handler: 事件处理函数，接收所有事件并自行过滤（支持同步/异步）
        """
        self._global_subscribers.append(handler)

    def listen(
        self,
        *event_types: type[object]
    ) -> Callable[[EventHandler], EventHandler]:
        """
        装饰器：订阅一个或多个事件类型

        用法：
        @event_bus.listen(NodeStartEvent, NodeInputEvent)
        async def on_node_event(event):
            if isinstance(event, NodeStartEvent):
                ...
            elif isinstance(event, NodeInputEvent):
                ...

        Args:
            event_types: 要订阅的事件类型（可多个）

        Returns:
            装饰器函数
        """
        def decorator(func: EventHandler) -> EventHandler:
            if event_types:
                # 订阅指定的事件类型
                for event_type in event_types:
                    self.subscribe(event_type, func)
            else:
                # 没有指定类型，订阅所有事件
                self.subscribe_all(func)
            return func
        return decorator

    def publish(self, event: object, *, detached: bool = False) -> None:
        """
        发布事件（后台异步执行，保证顺序）

        线程安全：可从任意线程调用。

        - 有 event loop 时：放入 ThreadSafeChannel，由 processor task 消费
        - 无 event loop 时：入队后尝试唤醒已有 processor（deferred processing）

        Args:
            event: 事件对象
        """
        import time as _time
        self._dbg_published += 1
        self._dbg_last_published_type = type(event).__name__
        self._dbg_last_published_at = _time.time()
        queued = _QueuedEvent(event=event, tracked=not detached)
        if queued.tracked:
            self._tracked_queued += 1
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # 无 event loop — 线程安全入队，然后尝试唤醒已有的 processor。
            # 不创建新线程/新 loop，保持事件处理的单线程保证。
            try:
                self._channel.put(queued)
            except ChannelClosed:
                if queued.tracked:
                    self._tracked_queued -= 1
                logger.warning(
                    "Event published after shutdown, dropping: %s",
                    type(event).__name__,
                )
                return
            self._try_wake_processor_from_sync()
            return

        # 线程安全入队
        try:
            self._channel.put(queued)
        except ChannelClosed:
            if queued.tracked:
                self._tracked_queued -= 1
            logger.warning(
                "Event published after shutdown, dropping: %s",
                type(event).__name__,
            )
            return

        # 确保 processor 在运行（懒启动）
        if self._processor_task is None or self._processor_task.done():
            self._start_processor(loop)

        if self._debug:
            dump = event.model_dump() if hasattr(event, "model_dump") else repr(event)
            logger.debug("Event published: %s", dump)

    def _start_processor(self, loop: asyncio.AbstractEventLoop) -> None:
        self._processor_task = loop.create_task(self._process_events())
        self._processor_loop = loop

    def _try_wake_processor_from_sync(self) -> None:
        """Ensure the processor task is running from a sync (non-async) context.

        Uses the attached or processor loop if available. No new threads or
        event loops are created, preserving the single-loop concurrency model.
        """
        if self._processor_task is not None and not self._processor_task.done():
            return  # processor already running, will drain the queue

        loop = self._attached_loop or self._processor_loop
        if loop is not None and loop.is_running() and not loop.is_closed():
            asyncio.run_coroutine_threadsafe(
                self._ensure_processor_started(),
                loop,
            )
            return

        # No loop available.  Events stay queued and will be processed once
        # attach() is called or an async-context publish() starts the processor.
        logger.debug(
            "No event loop available for processor; %d event(s) queued for deferred processing",
            len(self._channel),
        )

    async def _ensure_processor_started(self) -> None:
        loop = asyncio.get_running_loop()
        if self._processor_task is None or self._processor_task.done():
            self._start_processor(loop)

    @property
    def input_channel(self) -> InputChannel | None:
        """获取输入通道（如果已创建）"""
        return self._input_channel

    def create_input_channel(self, maxsize: int = 100) -> InputChannel:
        """创建并返回输入通道（幂等）

        InputChannel 基于 ThreadSafeChannel，天然支持跨 loop 使用，
        无需在 loop 切换时重建。
        """
        if self._input_channel is None:
            self._input_channel = InputChannel(maxsize=maxsize)
        return self._input_channel

    async def _process_events(self) -> None:
        """后台事件处理器：按顺序处理通道中的事件"""
        try:
            while True:
                try:
                    queued = await self._channel.get()
                    event = queued.event
                    self._handling_event = True
                    if queued.tracked:
                        self._tracked_queued -= 1
                        self._tracked_inflight += 1
                    try:
                        await self._handle_event(event)
                    finally:
                        if queued.tracked:
                            self._tracked_inflight -= 1
                        self._handling_event = False
                except ChannelClosed:
                    break
                except Exception as e:
                    logger.error(f"Error in event processor: {e}", exc_info=True)
        finally:
            self._processor_task = None
            self._processor_loop = None
            self._handling_event = False

    async def _await_processor_task(
        self,
        task: asyncio.Task,
        timeout: float,
    ) -> None:
        await asyncio.wait_for(asyncio.shield(task), timeout=timeout)

    async def _wait_for_processor_shutdown(
        self,
        task: asyncio.Task,
        timeout: float,
    ) -> None:
        if task.done():
            return

        owner_loop = self._processor_loop
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        if owner_loop is None or owner_loop.is_closed():
            return

        if owner_loop is current_loop:
            await self._await_processor_task(task, timeout)
            return

        if not owner_loop.is_running():
            return

        future = asyncio.run_coroutine_threadsafe(
            self._await_processor_task(task, timeout),
            owner_loop,
        )
        await asyncio.wrap_future(future)

    async def _handle_event(self, event: object) -> None:
        """
        处理单个事件（调用所有订阅者）

        Args:
            event: 事件对象
        """
        import time as _time
        self._dbg_handled += 1
        self._dbg_last_handled_type = type(event).__name__
        self._dbg_last_handled_at = _time.time()
        event_type = type(event)
        handlers_and_tasks = []

        # 收集特定类型的订阅者任务
        if event_type in self._subscribers:
            for handler in self._subscribers[event_type]:
                task = self._invoke_handler(handler, event)
                handlers_and_tasks.append((handler, task))

        # 收集全局订阅者任务
        for handler in self._global_subscribers:
            task = self._invoke_handler(handler, event)
            handlers_and_tasks.append((handler, task))

        # 并发执行所有任务（使用 return_exceptions 避免一个失败影响其他）
        if handlers_and_tasks:
            tasks = [task for _, task in handlers_and_tasks]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            # 统一错误处理：记录所有失败的处理器
            for (handler, _), result in zip(handlers_and_tasks, results):
                if isinstance(result, Exception):
                    handler_name = getattr(handler, '__name__', repr(handler))
                    logger.error(
                        f"Error in handler '{handler_name}' for event {event_type.__name__}: {result}",
                        exc_info=result
                    )

    async def _invoke_handler(
        self,
        handler: EventHandler,
        event: object
    ) -> Any:
        """
        调用单个处理器（自动判断同步/异步）

        Args:
            handler: 事件处理函数
            event: 事件对象

        Returns:
            处理器返回值（通常为 None）

        Raises:
            Exception: 处理器执行中的任何异常（由 publish 统一处理）
        """
        if asyncio.iscoroutinefunction(handler):
            # 异步函数直接调用
            handler_name = getattr(handler, '__qualname__', getattr(handler, '__name__', repr(handler)))
            self._dbg_in_handler = f"async:{handler_name}"
            try:
                return await handler(event)
            finally:
                self._dbg_in_handler = ""
        else:
            # 同步函数在线程池中执行，避免阻塞
            handler_name = getattr(handler, '__qualname__', getattr(handler, '__name__', repr(handler)))
            self._dbg_in_handler = f"sync:{handler_name}"
            try:
                return await asyncio.to_thread(handler, event)
            finally:
                self._dbg_in_handler = ""

    def unsubscribe(
        self,
        event_type: type[object],
        handler: EventHandler
    ) -> None:
        """
        取消订阅特定类型事件

        Args:
            event_type: 事件类型
            handler: 事件处理函数
        """
        if event_type in self._subscribers:
            try:
                self._subscribers[event_type].remove(handler)
            except ValueError:
                pass  # handler 不在列表中

    def unsubscribe_all(self, handler: EventHandler) -> None:
        """
        取消全局订阅

        Args:
            handler: 事件处理函数
        """
        try:
            self._global_subscribers.remove(handler)
        except ValueError:
            pass  # handler 不在列表中

    def clear(self) -> None:
        """清空所有订阅"""
        self._subscribers.clear()
        self._global_subscribers.clear()

    async def __aenter__(self) -> EventBus:
        """async with 支持：返回自身"""
        return self

    async def __aexit__(self, *args: Any) -> None:
        """async with 退出：shutdown + clear"""
        await self.shutdown()
        self.clear()

    async def shutdown(self) -> None:
        """
        优雅关闭事件总线

        关闭内部通道，等待处理器完成。
        """
        self._channel.close()

        if self._processor_task and not self._processor_task.done():
            try:
                await self._wait_for_processor_shutdown(self._processor_task, timeout=5.0)
            except (TimeoutError, asyncio.TimeoutError):
                logger.warning("Event processor shutdown timeout, cancelling task")
                task = self._processor_task
                owner_loop = self._processor_loop
                if task is not None and not task.done():
                    if owner_loop is not None and owner_loop.is_running() and not owner_loop.is_closed():
                        owner_loop.call_soon_threadsafe(task.cancel)
                    else:
                        task.cancel()

        # 重置通道以支持复用
        self._channel = ThreadSafeChannel()
        self._processor_task = None
        self._processor_loop = None
        self._handling_event = False
        self._tracked_queued = 0
        self._tracked_inflight = 0

    async def flush(self, timeout: float = 5.0, poll_interval: float = 0.01) -> None:
        """Wait until the current event queue and active handler finish draining."""

        loop = asyncio.get_running_loop()
        if self._tracked_queued > 0 and (self._processor_task is None or self._processor_task.done()):
            self._start_processor(loop)
        deadline = loop.time() + timeout

        while True:
            processor = self._processor_task
            if self._tracked_queued == 0 and self._tracked_inflight == 0:
                if processor is None or processor.done():
                    return
                # Tracked work is drained. Yield once so a just-finished processor
                # can clear task state before we return.
                await asyncio.sleep(0)
                if self._tracked_queued == 0 and self._tracked_inflight == 0:
                    return

            if loop.time() >= deadline:
                raise TimeoutError("EventBus.flush timed out while waiting for queued events")

            await asyncio.sleep(poll_interval)

    def stream(
        self,
        event_type: type[object] | None = None,
        filter: Callable[[object], bool] | None = None,
        buffer_size: int = 100
    ) -> EventStream:
        """
        创建事件流（异步迭代器）

        示例:
            # 流式获取所有事件
            async for event in event_bus.stream():
                print(f"Event: {type(event).__name__}")

            # 流式获取特定类型
            async for error in event_bus.stream(event_type=ErrorEvent):
                print(f"Error: {error.message}")

            # 使用自定义过滤器
            async for event in event_bus.stream(filter=lambda e: isinstance(e, NodeStartEvent)):
                print(f"Node: {event.node_name}")

            # 使用上下文管理器
            async with event_bus.stream() as stream:
                async for event in stream:
                    print(event)

        Args:
            event_type: 要过滤的事件类型（None 表示接收所有事件）
            filter: 自定义过滤函数（None 表示不过滤）
            buffer_size: 缓冲区大小

        Returns:
            事件流（AsyncIterator）
        """
        return EventStream(self, event_type, filter, buffer_size)


# ============================================================================
# Event Stream - 事件流
# ============================================================================

class EventStream:
    """
    事件流 - 将事件转换为异步迭代器

    特性：
    - 支持 `async for` 语法
    - 可选的类型过滤
    - 可配置缓冲区大小
    - 支持上下文管理器（自动清理）

    示例:
        # 流式获取所有事件
        async for event in event_bus.stream():
            print(f"Event: {type(event).__name__}")

        # 流式获取特定类型
            async for error in event_bus.stream(event_type=ErrorEvent):
                print(f"Error: {error.message}")

        # 使用自定义过滤器
        async for event in event_bus.stream(filter=lambda e: isinstance(e, NodeStartEvent)):
            print(f"Node: {event.node_name}")

        # 使用上下文管理器
        async with event_bus.stream() as stream:
            async for event in stream:
                print(event)
    """

    def __init__(
        self,
        event_bus: EventBus,
        event_type: type[object] | None = None,
        filter: Callable[[object], bool] | None = None,
        buffer_size: int = 100
    ) -> None:
        """
        初始化事件流

        Args:
            event_bus: EventBus 实例
            event_type: 要过滤的事件类型（None 表示接收所有事件）
            filter: 自定义过滤函数（None 表示不过滤）
            buffer_size: 缓冲区大小
        """
        self.event_bus: EventBus = event_bus
        self.event_type: type[object] | None = event_type
        self.filter: Callable[[object], bool] | None = filter
        self.queue: asyncio.Queue[object | None] = asyncio.Queue(maxsize=buffer_size)
        self._active: bool = False
        self._stopped: bool = False

    def __aiter__(self) -> AsyncIterator[object]:
        """Activate the stream before the first awaited item to avoid missing early events."""
        if not self._active:
            self._active = True
            self.event_bus.subscribe_all(self._on_event)
        return self

    async def __anext__(self) -> object:
        """
        获取下一个事件

        Returns:
            下一个符合过滤条件的事件

        Raises:
            StopAsyncIteration: 当流被停止时
        """
        # 从队列获取事件
        event = await self.queue.get()

        # 检查是否结束
        if event is None:
            # 清理
            self._active = False
            self.event_bus.unsubscribe_all(self._on_event)
            raise StopAsyncIteration

        return event

    async def _on_event(self, event: object) -> None:
        """
        事件处理器（由 EventBus 调用）

        声明为 async 以确保在 event loop 线程中执行，
        与 __anext__ 在同一个 loop 上操作 asyncio.Queue。

        Args:
            event: 接收到的事件
        """
        # 如果已停止，忽略事件
        if self._stopped:
            return

        # 过滤事件
        if not self._should_accept(event):
            return

        # 放入队列（非阻塞）
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            # 队列满了，丢弃最老的事件
            try:
                self.queue.get_nowait()
                self.queue.put_nowait(event)
            except Exception as e:
                logger.debug("Queue overflow fallback failed: %s", e)

    def _should_accept(self, event: object) -> bool:
        """
        判断是否接受事件

        Args:
            event: 事件对象

        Returns:
            是否接受该事件
        """
        # 类型过滤
        if self.event_type and not isinstance(event, self.event_type):
            return False

        # 自定义过滤器
        if self.filter:
            try:
                return self.filter(event)
            except Exception as e:
                logger.warning("Event filter error: %s", e)
                return False

        return True

    def stop(self) -> None:
        """停止流（发送结束标记）"""
        if not self._stopped:
            self._stopped = True
            # 放入结束标记
            try:
                self.queue.put_nowait(None)
            except asyncio.QueueFull:
                pass

    async def __aenter__(self) -> EventStream:
        """
        上下文管理器：进入

        Returns:
            self（允许 `async with` 语法）
        """
        return self

    async def __aexit__(self, *args: Any) -> None:
        """
        上下文管理器：退出（自动停止）

        Args:
            *args: 异常信息（如果有）
        """
        self.stop()

    def __repr__(self) -> str:
        status = "active" if self._active else "inactive"
        type_filter = f", type={self.event_type.__name__}" if self.event_type else ""
        return f"EventStream(status={status}{type_filter})"
