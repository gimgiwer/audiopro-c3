"""Generate a local preset prototype from the existing transport-patched MA 2.10.16."""

import sys
from hashlib import sha256
from pathlib import Path

TRANSPORT_SHA = "e96ba35400ddc385393977d3c4acbe9c2046543dc6e0a6995574f8299aaf9d8c"
PRESET_SHA = "444195f561df06653b9879abf449496576bac3177f438716ac0847935b1b5f04"
C3 = "02:00:00:00:00:57"
ROUTE = """
        if self.player_id == "02:00:00:00:00:57" and event_data in (
            "button c3_preset_1",
            "button c3_preset_2",
            "button c3_preset_3",
            "button c3_preset_4",
        ):
            await self._play_c3_preset(int(event_data[-1]))
            return
"""
METHOD = """
    async def _play_c3_preset(self, slot: int) -> None:
        # This is deliberately separate from aioslimproto's preset_N.single,
        # which may play an HTTP URL directly and skip the MA source controller.
        player_id = self.player_id
        players = self.mass.players
        queues = self.mass.player_queues
        key = f"preset_{slot}"
        def allowed() -> bool:
            # Pausing a live source keeps its session. Do not steal its output
            # or redirect a panel press to a group.
            return not (
                self.state.active_group
                or self.state.synced_to
                or any(member != player_id for member in self.state.group_members)
                or players.get_audio_source_session(player_id) is not None
                or queues.get(player_id) is None
            )

        async with players.get_group_and_player_lock(player_id):
            if not allowed():
                return
            uri = self.mass.config.get_raw_player_config_value(player_id, key)
            if not isinstance(uri, str) or not uri:
                return
            try:
                # The UI only offers playlists and radio. Fail closed if a
                # stale/manual config points at another type (e.g. live input).
                item = await self.mass.music.get_item_by_uri(uri)
                if item.media_type in (MediaType.PLAYLIST, MediaType.RADIO) and allowed():
                    await queues.play_media(player_id, item, option=QueueOption.REPLACE)
            except MusicAssistantError as err:
                self.logger.debug("C3 preset %d not opened: %s", slot, type(err).__name__)

"""


def candidate(transport: bytes) -> bytes:
    if sha256(transport).hexdigest() != TRANSPORT_SHA:
        raise ValueError("unexpected MA transport source")
    text = transport.decode()
    for before, after in (
        ("    PlayerType,\n", "    PlayerType,\n    QueueOption,\n"),
        (
            '        event_data = cast("str", event.data)\n',
            '        event_data = cast("str", event.data)\n' + ROUTE,
        ),
        (
            "    async def _set_preset_items(",
            METHOD + "    async def _set_preset_items(",
        ),
    ):
        if text.count(before) != 1:
            raise ValueError(f"unrecognized anchor: {before}")
        text = text.replace(before, after)
    compile(text, "c3-preset-candidate", "exec")
    data = text.encode()
    if sha256(data).hexdigest() != PRESET_SHA:
        raise ValueError("unexpected MA preset candidate")
    return data


if __name__ == "__main__":
    data = candidate(Path(sys.argv[1]).read_bytes())
    with Path(sys.argv[2]).open("xb") as file:
        file.write(data)
