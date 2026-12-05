"""The overall deadline (#36, D17): one instant per request, in a context variable."""

import asyncio

import pytest

from app.llm.deadline import overall_deadline, time_left, within_deadline


def test_no_deadline_open_means_nothing_fires_and_no_time_is_counted() -> None:
    async def scenario() -> None:
        assert time_left() is None
        async with within_deadline():
            await asyncio.sleep(0.02)

    asyncio.run(scenario())


def test_a_nested_deadline_never_extends_the_outer_one() -> None:
    async def scenario() -> tuple[float | None, float | None]:
        async with overall_deadline(5):
            async with overall_deadline(500):
                longer = time_left()
            async with overall_deadline(1):
                shorter = time_left()
        return longer, shorter

    longer, shorter = asyncio.run(scenario())

    assert longer is not None and 4 < longer <= 5
    assert shorter is not None and 0 < shorter <= 1


def test_the_deadline_is_gone_after_the_block_even_after_a_timeout() -> None:
    async def scenario() -> None:
        with pytest.raises(TimeoutError):
            async with overall_deadline(0.01), within_deadline():
                await asyncio.sleep(10)
        assert time_left() is None

    asyncio.run(scenario())


def test_a_deadline_that_has_passed_fires_at_the_first_await() -> None:
    async def scenario() -> None:
        async with overall_deadline(0):
            with pytest.raises(TimeoutError):
                async with within_deadline():
                    await asyncio.sleep(10)

    asyncio.run(scenario())


def test_a_timed_out_block_does_not_shorten_the_next_one_in_the_same_task() -> None:
    async def scenario() -> None:
        with pytest.raises(TimeoutError):
            async with overall_deadline(0.01), within_deadline():
                await asyncio.sleep(10)
        async with overall_deadline(10), within_deadline():
            await asyncio.sleep(0.05)
            left = time_left()
        assert left is not None and left > 9

    asyncio.run(scenario())


def test_a_call_timeout_shorter_than_the_deadline_fires_first() -> None:
    async def scenario() -> None:
        async with overall_deadline(10):
            with pytest.raises(TimeoutError):
                async with within_deadline(0.01):
                    await asyncio.sleep(10)

    asyncio.run(scenario())
