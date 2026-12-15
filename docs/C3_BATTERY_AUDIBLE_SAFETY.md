# C3 local low-battery chime: playback safety gate

Status: **blocked**. No player, daemon, amplifier, power or prompt setting
is changed by this review. A chime must not be enabled without a proven
way to give new music priority over alert audio on the real device.

## What was checked

- The legacy C daemon recognizes both the MCU low event and a numeric
  threshold crossing. Its global sound-prompt gate is off expressly because
  the ALSA sink can deadlock. Enabling that gate would also affect unrelated
  prompts. Rust's battery alert path does not play audio.
- The firmware routes the intended prompt PCM, **tts_in**, through its own
  software fader, then through Master and the **same dmix** as Squeezelite,
  Spotify, AirPlay, UPnP, timers and alarms. See files/etc/asound.conf.
  No independent, verified native MCU beep or separate speaker was found in
  the reviewed C3 stock-parity evidence. Do not invent a UART opcode.
- The Rust daemon's audio_active is a power-policy hint, not an exhaustive
  renderer check. With MA ownership it asks only whether MA says it is
  playing; other paths can exist. The companion pcm_active helper treats
  anything other than RUNNING/DRAINING, including missing or unreadable
  status, as false. Neither establishes that the output is unowned.
- Squeezelite's shipped close-delay is five seconds. Its PCM can still be
  open after a stop; conversely, another player can start immediately after
  a successful closed snapshot. The existing arbiter lock manages music
  transitions but explicitly does not govern prompts or admission to PCM.
  The HA ducking helper writes other players' gain, so reusing it would
  violate the requested behavior.
- The pinned ALSA 1.2.9 implementation confirms that SND_PCM_NONBLOCK is
  insufficient to bound the complete plugin path. Its dmix constructor
  acquires the direct IPC client semaphore, and dmix close acquires it too.
  pcm_direct.h's semaphore-down uses a waiting semop, without IPC_NOWAIT.
  Moving calls to a worker could protect the UART but not the shared audio
  path. The current Squeezelite init already allows extra time to exit,
  noting that terminating an ALSA client with SIGKILL can wedge dmix for all
  players until power cycling. A hard timeout is not a sufficient remedy.

A simple race survives even stricter status checks:

1. No player owns the PCM at the instant of the check.
2. A renderer receives a track before or while the chime acquires the PCM.
3. On shared dmix the audio can overlap. On exclusive hardware PCM the
   renderer can lose its open instead. Both are unacceptable substitutes for
   renderer/alert admission, and neither is safe just because the clip
   itself is short.

## Acceptance boundary for any later implementation

Require shared admission or renderer-priority cancellation in the actual
output architecture, not by opening the raw PCM, by pausing anything,
or by re-enabling legacy prompts. Validate busy and start-during-chime for
all supported renderers, as well as an error opening/closing the output,
with a nonblocking mock and a separate real audio smoke test. Do not enable
the candidate if these fail or if preserving the current player stack
without an architectural change is a requirement.

Only after that, an opt-in Rust warning can consume a fresh verified UART
low event or a real crossing to 15% or less while explicitly unplugged.
Keep unknown charger/source/mute or renderer/PCM state ineligible; a
genuine Wi-Fi source and known unmuted output are prerequisites. Do not
take events from the legacy FIFO or infer a reading from the boot default.
Latch one attempt per low-battery episode until a genuine recovery sample
of at least 21%; do not schedule retries when busy. Use a fixed,
pre-attenuated PCM asset under 0.5 seconds and validate gain on the actual
device without writing Master or any source fader. Do not send UART wake,
simulate playback, queue transport commands, or change MCU shutdown,
keepalive or battery protection to let the alert through.
