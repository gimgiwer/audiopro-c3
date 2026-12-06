#!/bin/sh
# Idempotently apply Audio Pro C3 integration patches inside the HA Music Assistant container.
set -eu

HA_HOST="${HA_HOST:-ha}"
CONTAINER="${CONTAINER:-app_d5369777_music_assistant}"
RESTART=0
if [ "${1:-}" = "--restart" ]; then
    RESTART=1
fi

ssh "$HA_HOST" "docker exec -i '$CONTAINER' python3 -" << 'PY'
from pathlib import Path
import py_compile
import music_assistant

BASE = Path(music_assistant.__file__).resolve().parent


def apply_idempotent(path: Path, replacements: list[tuple[str, str, str]]) -> bool:
    src = path.read_text()
    changed = False
    for name, old, new in replacements:
        if (new and new in src) or (not new and old not in src):
            print(f"{path.name}: {name} already applied")
            continue
        cnt = src.count(old)
        if cnt != 1:
            raise RuntimeError(f"{path.name}: expected 1 match for {name}, got {cnt}")
        src = src.replace(old, new, 1)
        changed = True
        print(f"{path.name}: applied {name}")
    if changed:
        path.write_text(src)
    return changed


p_sq = BASE / "providers/squeezelite/player.py"
apply_idempotent(
    p_sq,
    [
        (
            "low_latency_thresholds",
            "            autostart=auto_play,\n        )",
            "            autostart=auto_play,\n"
            "            stream_threshold=32 if audio_source_active else 200,\n"
            "            output_threshold=2 if audio_source_active else 20,\n"
            "        )",
        ),
        (
            "cli_transport_buttons",
            '        event_data = cast("str", event.data)\n'
            "        queue = self.mass.player_queues.get_active_queue(self.player_id)\n"
            "        if not queue:\n"
            "            return\n",
            '        event_data = cast("str", event.data)\n'
            '        if event_data == "button play_pause":\n'
            "            await self.mass.players.cmd_play_pause(self.player_id)\n"
            "            return\n"
            '        if event_data == "button play":\n'
            "            await self.mass.players.cmd_play(self.player_id)\n"
            "            return\n"
            '        if event_data == "button pause":\n'
            "            await self.mass.players.cmd_pause(self.player_id)\n"
            "            return\n"
            '        if event_data in ("button jump_fwd", "button fwd"):\n'
            "            await self.mass.players.cmd_next_track(self.player_id)\n"
            "            return\n"
            '        if event_data in ("button jump_rew", "button rew"):\n'
            "            await self.mass.players.cmd_previous_track(self.player_id)\n"
            "            return\n"
            "        queue = self.mass.player_queues.get_active_queue(self.player_id)\n"
            "        if not queue:\n"
            "            return\n",
        ),
        (
            "dedupe_fwd_rew",
            '        elif event_data in ("button jump_fwd", "button fwd"):\n'
            "            await self.mass.player_queues.next(queue.queue_id)\n"
            '        elif event_data in ("button jump_rew", "button rew"):\n'
            "            await self.mass.player_queues.previous(queue.queue_id)\n",
            "",
        ),
    ],
)

p_sc = BASE / "providers/spotify_connect/provider.py"
apply_idempotent(
    p_sc,
    [
        (
            "pending_vol_tasks_init",
            "        self._unsubscribe: Callable[[], None] | None = None\n",
            "        self._unsubscribe: Callable[[], None] | None = None\n"
            "        self._pending_vol_tasks: dict[str, asyncio.Task[None]] = {}\n",
        ),
        (
            "pending_vol_tasks_unload",
            "        if self._unsubscribe is not None:\n"
            "            self._unsubscribe()\n"
            "            self._unsubscribe = None\n",
            "        if self._unsubscribe is not None:\n"
            "            self._unsubscribe()\n"
            "            self._unsubscribe = None\n"
            "        for task in self._pending_vol_tasks.values():\n"
            "            task.cancel()\n"
            "        self._pending_vol_tasks.clear()\n",
        ),
        (
            "player_updated_hook",
            "        if event.event == EventType.PLAYER_ADDED and event.object_id:\n"
            "            # a re-registered player earns a permanently failed daemon a fresh start\n"
            "            self._failed_player_ids.discard(event.object_id)\n"
            "        await self._reconcile()\n",
            "        if event.event == EventType.PLAYER_UPDATED and event.object_id:\n"
            "            self._schedule_volume_sync_for_player(event.object_id)\n"
            "        if event.event == EventType.PLAYER_ADDED and event.object_id:\n"
            "            # a re-registered player earns a permanently failed daemon a fresh start\n"
            "            self._failed_player_ids.discard(event.object_id)\n"
            "        await self._reconcile()\n",
        ),
        (
            "schedule_volume_sync",
            "    async def _sync_player_volume_to_spotify(self, daemon: _PlayerDaemon, player_id: str) -> None:\n",
            "    def _schedule_volume_sync_for_player(self, player_id: str) -> None:\n"
            '        """Debounce volume sync to Spotify when a player volume updates outside cmd_volume_set."""\n'
            "        for daemon in self._daemons.values():\n"
            "            if daemon.in_use_by_player != player_id:\n"
            "                continue\n"
            "            if not daemon.playing and not daemon.spotify_session_active:\n"
            "                continue\n"
            "            player = self.mass.players.get_player(player_id)\n"
            "            if player is None:\n"
            "                continue\n"
            "            vol = player.state.volume_level\n"
            "            if vol is None:\n"
            "                vol = player.state.group_volume\n"
            "            if vol is None or max(0, min(100, vol)) == daemon.last_volume_sent:\n"
            "                continue\n"
            "            if prev := self._pending_vol_tasks.pop(daemon.player_id, None):\n"
            "                prev.cancel()\n\n"
            "            async def _debounced_sync(d: _PlayerDaemon = daemon, pid: str = player_id) -> None:\n"
            "                try:\n"
            "                    await asyncio.sleep(0.12)\n"
            "                    await self._sync_player_volume_to_spotify(d, pid)\n"
            "                except asyncio.CancelledError:\n"
            "                    return\n"
            "                finally:\n"
            "                    if self._pending_vol_tasks.get(d.player_id) is asyncio.current_task():\n"
            "                        self._pending_vol_tasks.pop(d.player_id, None)\n\n"
            "            self._pending_vol_tasks[daemon.player_id] = self.mass.create_task(_debounced_sync())\n\n"
            "    async def _sync_player_volume_to_spotify(self, daemon: _PlayerDaemon, player_id: str) -> None:\n",
        ),
    ],
)

p_au = BASE / "controllers/streams/audio.py"
apply_idempotent(
    p_au,
    [
        (
            "low_initial_burst",
            'extra_input_args += ["-readrate", "1", "-readrate_initial_burst", "0.5"]',
            'extra_input_args += ["-readrate", "1", "-readrate_initial_burst", "0.15"]',
        ),
    ],
)

for f in (p_sq, p_sc, p_au):
    py_compile.compile(str(f), doraise=True)
print("MA_PATCH_AND_PYCOMPILE_OK")
PY

if [ "$RESTART" -eq 1 ]; then
    ssh "$HA_HOST" "docker restart '$CONTAINER'"
    echo "Restarted $CONTAINER"
fi
