"""Operational audio counters for the dedicated Wema worker. No audio or identifiers."""
import asyncio
import logging

from livekit import rtc

logger = logging.getLogger(__name__)


async def sample(participant, inbound):
    side = "inbound_rtp" if inbound else "outbound_rtp"
    for publication in participant.track_publications.values():
        track = publication.track
        if track is None or track.kind != rtc.TrackKind.KIND_AUDIO:
            continue
        if publication.muted:
            return "muted", None
        stats = await asyncio.wait_for(track.get_stats(), timeout=1.5)
        for report in stats:
            if report.HasField(side):
                stream = getattr(report, side)
                if stream.stream.kind == "audio":
                    count = stream.received.packets_received if inbound else stream.sent.packets_sent
                    return "live", (stream.stream.ssrc, count)
    return "unavailable", None


def delta(previous, current):
    if previous is None or current is None or previous[0] != current[0] or current[1] < previous[1]:
        return None
    return current[1] - previous[1]


async def observe(bridge):
    previous = [None, None]
    while not bridge.closed:
        await asyncio.sleep(5)
        caller = bridge.caller()
        if caller is None:
            previous = [None, None]
            continue
        samples = await asyncio.gather(
            sample(caller, True), sample(bridge.ctx.room.local_participant, False),
            return_exceptions=True,
        )
        values = []
        for i, result in enumerate(samples):
            state, current = ("error", None) if isinstance(result, BaseException) else result
            values.extend([state, delta(previous[i], current)])
            previous[i] = current
        logger.info("[WEMA_MEDIA] input=%s rx_packets=%s output=%s tx_packets=%s", *values)
