use std::fs::OpenOptions;
use std::io::{self, Read};
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

pub(crate) const PCM_STATUS_PATH: &str = "/proc/asound/card0/pcm0p/sub0/status";
const PCM_STATUS_CARD1: &str = "/proc/asound/card1/pcm0p/sub0/status";
const DUCK_LOCK: &str = "/tmp/ha_ducking.lock";
const PAUSED_STATE: &str = "/tmp/paused_players.state";
const STALL_TICKS: u8 = 6;
const STALL_TICKS_ZERO: u8 = 12;
const STALL_COOLDOWN_S: u64 = 120;
const STALL_MAX_TRIES: u8 = 3;

pub(crate) fn default_route_iface() -> Option<String> {
    let mut buffer = [0; 8192];
    let routes = read_limited("/proc/net/route", &mut buffer).ok()?;
    lowest_default_route(routes).map(str::to_owned)
}

fn lowest_default_route(routes: &str) -> Option<&str> {
    routes
        .lines()
        .filter_map(|line| {
            let mut fields = line.split_ascii_whitespace();
            let iface = fields.next()?;
            let dest = u32::from_str_radix(fields.next()?, 16).ok()?;
            let metric = fields.nth(4)?.parse::<u32>().ok()?;
            let mask = u32::from_str_radix(fields.next()?, 16).ok()?;
            (dest == 0 && mask == 0).then_some((iface, metric))
        })
        .min_by_key(|(_, metric)| *metric)
        .map(|(iface, _)| iface)
}

pub(crate) fn pcm_active() -> bool {
    [PCM_STATUS_PATH, PCM_STATUS_CARD1].into_iter().any(|path| {
        let mut buffer = [0; 128];
        read_limited(path, &mut buffer)
            .is_ok_and(|status| matches!(field(status, "state"), Some("RUNNING" | "DRAINING")))
    })
}

fn read_limited(path: impl AsRef<Path>, buffer: &mut [u8]) -> io::Result<&str> {
    let mut file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK)
        .open(path)?;
    let len = file.read(buffer)?;
    std::str::from_utf8(&buffer[..len])
        .map_err(|err| io::Error::new(io::ErrorKind::InvalidData, err))
}

fn field<'a>(text: &'a str, key: &str) -> Option<&'a str> {
    text.lines().find_map(|line| {
        let (name, value) = line.split_once(':')?;
        (name.trim_ascii_end() == key).then(|| value.trim_ascii())
    })
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Stream {
    hw: u64,
    trigger: [u8; 48],
    tid: i32,
}

impl Stream {
    fn parse(status: &str) -> Option<Self> {
        if field(status, "state") != Some("RUNNING") {
            return None;
        }
        let hw = field(status, "hw_ptr")?.parse().ok()?;
        // The status timestamp can change on each read even with a stalled hw_ptr.
        let trigger = field(status, "trigger_time").filter(|s| !s.is_empty())?;
        let mut trigger_buf = [0; 48];
        trigger_buf
            .get_mut(..trigger.len())?
            .copy_from_slice(trigger.as_bytes());
        let tid = field(status, "owner_pid")
            .and_then(|value| value.parse().ok())
            .unwrap_or(0);
        Some(Self {
            hw,
            trigger: trigger_buf,
            tid,
        })
    }
}

fn service(name: &str) -> Option<&'static str> {
    match name.trim_ascii_end() {
        "squeezelite" => Some("squeezelite"),
        "shairport-sync" => Some("shairport-sync"),
        "librespot" => Some("librespot"),
        _ => None,
    }
}

fn owner_service(tid: i32) -> Option<(&'static str, i32)> {
    if tid <= 0 {
        return None;
    }
    let mut status = [0; 512];
    let status = read_limited(format!("/proc/{tid}/status"), &mut status).ok()?;
    // owner_pid is a thread ID; the process owns the service name.
    let tgid: i32 = field(status, "Tgid")?.parse().ok()?;
    if tgid <= 0 {
        return None;
    }
    let mut name = [0; 64];
    let name = read_limited(format!("/proc/{tgid}/comm"), &mut name).ok()?;
    Some((service(name)?, tgid))
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum StallAction {
    Recover {
        service: &'static str,
        owner: i32,
        attempt: u8,
    },
    Unknown {
        tid: i32,
    },
    Exhausted,
}

#[derive(Default)]
pub(crate) struct Stall {
    last: Option<Stream>,
    ticks: u8,
    tries: u8,
    last_action: Option<u64>,
}

impl Stall {
    pub(crate) fn poll(&mut self, now_secs: u64) -> Option<StallAction> {
        let mut buffer = [0; 1024];
        let stream = read_limited(PCM_STATUS_PATH, &mut buffer)
            .ok()
            .and_then(Stream::parse);
        self.check(now_secs, stream, owner_service)
    }

    fn check(
        &mut self,
        now: u64,
        stream: Option<Stream>,
        lookup: impl FnOnce(i32) -> Option<(&'static str, i32)>,
    ) -> Option<StallAction> {
        if stream.is_none() || self.last != stream {
            if let (Some(previous), Some(current)) = (self.last, stream)
                && previous.tid == current.tid
                && previous.trigger == current.trigger
                && previous.hw != current.hw
            {
                self.tries = 0;
            }
            self.last = stream;
            self.ticks = 0;
            return None;
        }
        let stream = stream?;
        self.ticks = self.ticks.saturating_add(1);

        // A newly opened substream starts at zero; wait longer before calling it stuck.
        let limit = if stream.hw == 0 {
            STALL_TICKS_ZERO
        } else {
            STALL_TICKS
        };
        if self.ticks < limit
            || self
                .last_action
                .is_some_and(|last| now.saturating_sub(last) < STALL_COOLDOWN_S)
        {
            return None;
        }
        self.last_action = Some(now);
        if self.tries == STALL_MAX_TRIES {
            self.tries += 1;
            return Some(StallAction::Exhausted);
        }
        if self.tries > STALL_MAX_TRIES {
            return None;
        }
        self.ticks = 0;

        let Some((service, owner)) = lookup(stream.tid) else {
            return Some(StallAction::Unknown { tid: stream.tid });
        };
        self.tries += 1;
        Some(StallAction::Recover {
            service,
            owner,
            attempt: self.tries,
        })
    }
}

pub(crate) fn for_abandoned_ducks(shared_spotify: bool, visit: impl FnMut(&'static str)) {
    // These state files also cover intentional ducking across separate commands.
    if Path::new("/tmp/ha_ducking.levels").is_file()
        || Path::new("/tmp/alarm_prev_faders").is_file()
    {
        return;
    }
    for_abandoned_ducks_at(
        Path::new(DUCK_LOCK),
        Path::new(PAUSED_STATE),
        shared_spotify,
        visit,
    );
}

fn for_abandoned_ducks_at(
    lock: &Path,
    paused: &Path,
    shared_spotify: bool,
    mut visit: impl FnMut(&'static str),
) {
    let Ok(lock) = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(lock)
    else {
        return;
    };
    // Hold the lock through restore so ducking can't race this sweep.
    if lock.try_lock().is_err() {
        return;
    }
    if shared_spotify {
        visit("Spotify");
    }
    let mut buffer = [0; 128];
    let paused = read_limited(paused, &mut buffer).unwrap_or_default();
    for ctl in ["Music", "TTS", "Alarm", "Timer", "Squeeze", "UPnP"] {
        let pause_marker = match ctl {
            "Squeeze" => Some("squeeze"),
            _ => None,
        };
        if pause_marker.is_some_and(|mark| paused.split_ascii_whitespace().any(|word| word == mark))
        {
            continue;
        }
        visit(ctl);
    }
}

#[cfg(test)]
#[path = "power_tests.rs"]
mod tests;
