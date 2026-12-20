"""Consumer-group reads shared by the ingest worker and the interview finisher (D79)."""

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from .config import JobsConfig

Message = tuple[str, dict[str, str] | None]  # (stream id, fields)


async def ensure_group(redis: Redis, stream: str, group: str) -> None:
    try:
        await redis.xgroup_create(stream, group, id="0", mkstream=True)
    except ResponseError as e:
        if "BUSYGROUP" not in str(e):  # the group already exists
            raise


async def next_message(
    redis: Redis, config: JobsConfig, stream: str, consumer: str
) -> Message | None:
    """An entry left pending too long by any consumer, else a new one (blocks)."""
    _, claimed, *_ = await redis.xautoclaim(
        stream,
        config.group,
        consumer,
        min_idle_time=config.reclaim_idle_ms,
        start_id="0-0",
        count=1,
    )
    if claimed:
        return claimed[0]
    reply = await redis.xreadgroup(
        config.group, consumer, {stream: ">"}, count=1, block=config.block_ms
    )
    return reply[0][1][0] if reply else None


async def deliveries(redis: Redis, stream: str, group: str, message_id: str) -> int:
    rows = await redis.xpending_range(
        stream, group, min=message_id, max=message_id, count=1
    )
    return rows[0]["times_delivered"] if rows else 1
