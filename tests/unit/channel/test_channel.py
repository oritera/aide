"""Tests for ThreadSafeChannel — core cross-thread primitive."""

from __future__ import annotations

import asyncio
import threading

import pytest

from intent_core.runtime.channel import ChannelClosed, ChannelFull, ThreadSafeChannel


class TestBasicPutGet:
    @pytest.mark.asyncio
    async def test_put_then_get(self):
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        ch.put("hello")
        assert await ch.get() == "hello"

    @pytest.mark.asyncio
    async def test_get_then_put(self):
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        task = asyncio.create_task(ch.get())
        await asyncio.sleep(0.01)
        ch.put("world")
        assert await task == "world"

    @pytest.mark.asyncio
    async def test_fifo_order(self):
        ch: ThreadSafeChannel[int] = ThreadSafeChannel()
        for i in range(5):
            ch.put(i)
        results = [await ch.get() for _ in range(5)]
        assert results == [0, 1, 2, 3, 4]

    def test_try_get_empty(self):
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        assert ch.try_get() is None

    def test_try_get_has_item(self):
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        ch.put("x")
        assert ch.try_get() == "x"
        assert ch.try_get() is None


class TestCrossThread:
    @pytest.mark.asyncio
    async def test_cross_thread_put_async_get(self):
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        done = asyncio.Event()

        def producer():
            for i in range(3):
                ch.put(f"msg-{i}")

        thread = threading.Thread(target=producer, daemon=True)

        results = []
        task = asyncio.create_task(ch.get())
        thread.start()
        results.append(await task)
        results.append(await ch.get())
        results.append(await ch.get())
        thread.join(timeout=2)

        assert results == ["msg-0", "msg-1", "msg-2"]

    @pytest.mark.asyncio
    async def test_many_producers(self):
        ch: ThreadSafeChannel[int] = ThreadSafeChannel()
        n_threads = 4
        n_items = 50

        def producer(start: int):
            for i in range(n_items):
                ch.put(start + i)

        threads = [
            threading.Thread(target=producer, args=(t * n_items,), daemon=True)
            for t in range(n_threads)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        results = set()
        for _ in range(n_threads * n_items):
            results.add(await ch.get())
        assert len(results) == n_threads * n_items


class TestBounded:
    def test_full_raises(self):
        ch: ThreadSafeChannel[int] = ThreadSafeChannel(maxsize=2)
        ch.put(1)
        ch.put(2)
        with pytest.raises(ChannelFull):
            ch.put(3)

    @pytest.mark.asyncio
    async def test_drain_then_put(self):
        ch: ThreadSafeChannel[int] = ThreadSafeChannel(maxsize=1)
        ch.put(1)
        assert await ch.get() == 1
        ch.put(2)
        assert await ch.get() == 2


class TestClose:
    @pytest.mark.asyncio
    async def test_close_wakes_waiting_get(self):
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        task = asyncio.create_task(ch.get())
        await asyncio.sleep(0.01)
        ch.close()
        with pytest.raises(ChannelClosed):
            await task

    def test_put_after_close_raises(self):
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        ch.close()
        with pytest.raises(ChannelClosed):
            ch.put("x")

    @pytest.mark.asyncio
    async def test_get_after_close_with_buffer(self):
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        ch.put("buffered")
        ch.close()
        # Buffered item is still retrievable
        assert await ch.get() == "buffered"
        # Next get raises
        with pytest.raises(ChannelClosed):
            await ch.get()

    def test_close_idempotent(self):
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        ch.close()
        ch.close()  # should not raise
        assert ch.closed

    @pytest.mark.asyncio
    async def test_close_from_another_thread(self):
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        task = asyncio.create_task(ch.get())
        await asyncio.sleep(0.01)

        def closer():
            ch.close()

        thread = threading.Thread(target=closer, daemon=True)
        thread.start()
        thread.join(timeout=2)

        with pytest.raises(ChannelClosed):
            await task


class TestLen:
    def test_len(self):
        ch: ThreadSafeChannel[int] = ThreadSafeChannel()
        assert len(ch) == 0
        ch.put(1)
        ch.put(2)
        assert len(ch) == 2
        ch.try_get()
        assert len(ch) == 1


class TestMultipleWaitersClose:
    @pytest.mark.asyncio
    async def test_five_waiters_all_wake_on_close(self):
        """5 coroutines awaiting get(), then close() — all get ChannelClosed."""
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        tasks = [asyncio.create_task(ch.get()) for _ in range(5)]
        await asyncio.sleep(0.02)
        ch.close()
        for t in tasks:
            with pytest.raises(ChannelClosed):
                await t

    @pytest.mark.asyncio
    async def test_cancelled_waiter_then_put_delivers_to_next(self):
        """Waiter cancelled via timeout, then put() delivers to next waiter."""
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        task1 = asyncio.create_task(ch.get())
        task2 = asyncio.create_task(ch.get())
        await asyncio.sleep(0.02)
        task1.cancel()
        try:
            await task1
        except asyncio.CancelledError:
            pass
        ch.put("for-task2")
        assert await task2 == "for-task2"

    @pytest.mark.asyncio
    async def test_mixed_cancel_and_close(self):
        """Some waiters cancelled, then close() — remaining get ChannelClosed."""
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        tasks = [asyncio.create_task(ch.get()) for _ in range(4)]
        await asyncio.sleep(0.02)

        # Cancel first two
        tasks[0].cancel()
        tasks[1].cancel()
        for t in tasks[:2]:
            try:
                await t
            except asyncio.CancelledError:
                pass

        # Close wakes the remaining two
        ch.close()
        for t in tasks[2:]:
            with pytest.raises(ChannelClosed):
                await t


class TestPutCloseRace:
    @pytest.mark.asyncio
    async def test_concurrent_put_and_close_from_threads(self):
        """Multiple threads doing put() while another does close(). No crash."""
        import time

        ch: ThreadSafeChannel[int] = ThreadSafeChannel()

        def putter(start: int):
            for i in range(50):
                try:
                    ch.put(start + i)
                except ChannelClosed:
                    break

        def closer():
            time.sleep(0.005)
            ch.close()

        threads = [
            threading.Thread(target=putter, args=(0,), daemon=True),
            threading.Thread(target=putter, args=(100,), daemon=True),
            threading.Thread(target=closer, daemon=True),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        # Drain whatever was buffered
        delivered: list[int] = []
        while True:
            item = ch.try_get()
            if item is None:
                break
            delivered.append(item)

        assert ch.closed
        # No crash = success; some items may have been delivered

    @pytest.mark.asyncio
    async def test_put_close_get_interleaved(self):
        """put(), close(), then get() returns buffered item before raising."""
        ch: ThreadSafeChannel[str] = ThreadSafeChannel()
        ch.put("buffered")

        def close_soon():
            import time
            time.sleep(0.01)
            ch.close()

        thread = threading.Thread(target=close_soon, daemon=True)
        thread.start()

        # Should get buffered item
        assert await ch.get() == "buffered"
        thread.join(timeout=2)

        # Next get raises
        with pytest.raises(ChannelClosed):
            await ch.get()
