"""Generate a local preset prototype from the existing transport-patched MA 2.10.16."""

import argparse
import re
from hashlib import sha256
from pathlib import Path

import c3_transport

MAC = re.compile(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", flags=re.ASCII)
TRANSPORT_TARGET = re.compile(
    rb'^        if self\.player_id == "(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}":$',
    flags=re.MULTILINE,
)
ROUTE = """
        if self.player_id == "@PLAYER_MAC@" and event_data in (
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


def validated_target(player_mac: str) -> str:
    if (
        MAC.fullmatch(player_mac) is None
        or int(player_mac[:2], 16) & 1
        or int(player_mac.replace(":", ""), 16) == 0
    ):
        raise ValueError("expected a nonzero unicast MAC in colon-separated notation")
    # Identity comes from MA. Preserve its exact case rather than guessing it.
    return player_mac


def target_transport(stock: bytes, player_mac: str) -> bytes:
    player_mac = validated_target(player_mac)
    if sha256(stock).hexdigest() != c3_transport.STOCK:
        raise ValueError("unexpected stock MA 2.10.16 player source")
    if stock.count(c3_transport.ANCHOR) != 1:
        raise ValueError("unexpected MA transport anchor")
    target = f'        if self.player_id == "{player_mac}":'.encode("ascii")
    route, occurrences = TRANSPORT_TARGET.subn(target, c3_transport.ROUTE)
    if occurrences != 1:
        raise ValueError("unexpected transport route template")
    return stock.replace(c3_transport.ANCHOR, c3_transport.ANCHOR + route, 1)


def candidate(stock: bytes, transport: bytes, player_mac: str) -> bytes:
    if transport != target_transport(stock, player_mac):
        raise ValueError(
            "MA transport source does not match the pinned stock and target"
        )
    text = transport.decode()
    for before, after in (
        ("    PlayerType,\n", "    PlayerType,\n    QueueOption,\n"),
        (
            '        event_data = cast("str", event.data)\n',
            '        event_data = cast("str", event.data)\n'
            + ROUTE.replace("@PLAYER_MAC@", player_mac),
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
    return text.encode()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--player-mac", required=True, help="exact direct MA player ID")
    parser.add_argument("stock", type=Path, help="pristine MA 2.10.16 player.py")
    parser.add_argument(
        "transport", type=Path, help="existing transport-only player.py"
    )
    parser.add_argument("output", type=Path, help="new offline output; must not exist")
    args = parser.parse_args()
    try:
        transport = args.transport.read_bytes()
        data = candidate(args.stock.read_bytes(), transport, args.player_mac)
        with args.output.open("xb") as file:
            file.write(data)
    except (OSError, ValueError, SyntaxError) as err:
        parser.exit(2, f"C3 preset: {err}\n")
    print(f"transport SHA-256: {sha256(transport).hexdigest()}")
    print(f"preset SHA-256: {sha256(data).hexdigest()}")


if __name__ == "__main__":
    main()
