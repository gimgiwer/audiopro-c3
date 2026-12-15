use std::fs;
use std::io;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use crate::config::Config;
use crate::frame::Reader;
use crate::ma::{MaClient, MaMode, MaStatus};
use crate::mixer::Mixer;
use crate::mqtt::{self, Mqtt};
use crate::os::{Fifo, Uart, Watchdog};
use crate::panel::{
    Action, BatteryAlert, Panel, PanelPresetRoute, Snapshot, Source, Transport, panel_preset_route,
};
use crate::source_lease::SourceLease;
use crate::ubus::{self, Arg, Reply, Rpc, Ubus};

const TTY: &str = "/dev/ttyS0";
const FIFO: &str = "/tmp/mcu_cmd_fifo";
const WDT: &str = "/dev/watchdog";
const VOLUME_FILE: &str = "/etc/mcud.volume";
const BATTERY_FILE: &str = "/tmp/battery_status";
const SOURCE_FILE: &str = "/tmp/audio_source";
const META_FILE: &str = "/tmp/audiopro_meta.json";
// Two LMS poll intervals. This selects the wire verb only, never success.
const RECENT_PRESET_TOGGLE: Duration = Duration::from_secs(2);

static STOP: AtomicBool = AtomicBool::new(false);

extern "C" fn stop(_: libc::c_int) {
    STOP.store(true, Ordering::Relaxed);
}

#[derive(Clone, Copy)]
enum Input {
    Uart,
    Fifo,
    Ma,
    Mqtt,
    Mixer,
    Ubus,
}

#[derive(Default)]
struct PlaybackMirror(Option<bool>);

impl PlaybackMirror {
    fn update(&mut self, playing: bool, mixer_ready: bool) -> Option<&'static [u8]> {
        let wire = playing && mixer_ready;
        if self.0.replace(wire) == Some(wire) {
            None
        } else if wire {
            Some(b"AXX+PLY+001\n")
        } else {
            Some(b"AXX+PLY+000\n")
        }
    }
}

enum Event {
    Button(String),
    Battery,
    Source,
}

struct Daemon {
    cfg: Config,
    started: Instant,
    uart: Option<Uart>,
    uart_retry: Instant,
    fifo: Fifo,
    read: Reader,
    panel: Panel,
    source_lease: Option<SourceLease>,
    actions: Vec<Action>,
    effects: Vec<Event>,
    children: Vec<Child>,
    watchdog: Option<Watchdog>,
    mixer: Option<Mixer>,
    user_muted: bool,
    mqtt: Option<Mqtt>,
    ma: MaClient,
    #[cfg(feature = "album-palette")]
    palette_socket: Option<std::os::unix::net::UnixDatagram>,
    status: MaStatus,
    wrote_meta: bool,
    last_meta: Option<String>,
    ma_volume_target: Option<(i32, Instant)>,
    ma_preset_emitted: Option<Instant>,
    mixer_target: i32,
    volume: i32,
    volume_persist: Option<Instant>,
    volume_sync: Option<Instant>,
    volume_publish: Option<Instant>,
    published_volume_at: Option<Instant>,
    muted: bool,
    playing: bool,
    playback_mirror: PlaybackMirror,
    sta: i32,
    ra0: i32,
    eth: i32,
    www: i32,
    net: i32,
    last_activity: Instant,
    no_network_since: Option<Instant>,
    sleep_at: Option<Instant>,
    sleep_left: i32,
    last_keepalive: Instant,
    next_tick: Instant,
    poweroff: bool,
}

impl Daemon {
    fn open(cfg: Config) -> io::Result<Self> {
        let now = Instant::now();
        let source_lease = match SourceLease::open() {
            Ok(lease) => Some(lease),
            Err(err) if err.kind() == io::ErrorKind::WouldBlock => {
                return Err(io::Error::other("another Rust mcud owns the source lease"));
            }
            Err(err) => {
                eprintln!("mcud: source lease unavailable: {err}");
                None
            }
        };
        update_source_mirror(None);
        let uart = Uart::open(Path::new(TTY))?;
        let fifo = Fifo::open(Path::new(FIFO))?;
        let volume = read_state(VOLUME_FILE)
            .ok()
            .and_then(|s| str::from_utf8(&s).ok()?.trim().parse::<i32>().ok())
            .filter(|v| (0..=100).contains(v))
            .unwrap_or(cfg.volume);
        let mut panel = Panel::default();
        if let Ok(battery) = read_state(BATTERY_FILE) {
            panel.restore_battery(&battery);
        }
        let ma = MaClient::new(cfg.ma_host.clone(), cfg.ma_port, cfg.ma_owns)
            .with_event_status(cfg.ma_event_status);
        #[cfg(feature = "album-palette")]
        let (ma, palette_socket) = configure_palette(ma, &cfg, now);
        let mixer = init_mixer(volume)
            .inspect_err(|err| eprintln!("mcud: ALSA not ready; keeping mute: {err}"))
            .ok();
        let muted = mixer.is_none();
        let mqtt = cfg
            .mqtt
            .then(|| Mqtt::open(&cfg, now))
            .and_then(|r| r.inspect_err(|e| eprintln!("mcud: MQTT: {e}")).ok());
        let iface = default_route();
        let net = i32::from(iface.is_some());
        Ok(Self {
            cfg,
            started: now,
            uart: Some(uart),
            uart_retry: now,
            fifo,
            read: Reader::default(),
            panel,
            source_lease,
            actions: Vec::with_capacity(8),
            effects: Vec::new(),
            children: Vec::new(),
            watchdog: None,
            mixer,
            user_muted: false,
            mqtt,
            ma,
            #[cfg(feature = "album-palette")]
            palette_socket,
            status: MaStatus::default(),
            wrote_meta: false,
            last_meta: None,
            ma_volume_target: None,
            ma_preset_emitted: None,
            mixer_target: volume,
            volume,
            volume_persist: None,
            volume_sync: None,
            volume_publish: None,
            published_volume_at: None,
            muted,
            playing: false,
            playback_mirror: PlaybackMirror::default(),
            sta: net,
            ra0: 0,
            eth: i32::from(iface.is_some_and(|s| s.starts_with("eth"))),
            www: net,
            net,
            last_activity: now,
            no_network_since: None,
            sleep_at: None,
            sleep_left: 0,
            last_keepalive: now,
            next_tick: now,
            poweroff: false,
        })
    }

    fn clock(&self, now: Instant) -> u64 {
        now.saturating_duration_since(self.started).as_millis() as u64
    }

    fn tx(&mut self, data: &[u8]) {
        if self.cfg.log >= 3 {
            eprintln!(
                "mcud: UART TX: [{}]",
                String::from_utf8_lossy(data).trim_end()
            );
        }
        if let Some(Err(err)) = self.uart.as_mut().map(|uart| uart.queue(data)) {
            self.serial_error(err);
        }
    }

    fn publish_source(&mut self, source: Option<Source>) {
        if let Some(lease) = &self.source_lease
            && let Err(err) = lease.set(source)
        {
            // Dropping the fd revokes this record even when its old bytes remain.
            self.source_lease = None;
            eprintln!("mcud: source lease revoked: {err}");
        }
        update_source_mirror(source);
        #[cfg(feature = "album-palette")]
        if source != Some(Source::Wifi) || self.source_lease.is_none() {
            self.ma.revoke_palette();
            self.emit_palette();
        }
    }

    fn clear_source(&mut self) {
        #[cfg(feature = "album-palette")]
        {
            self.ma.revoke_palette();
            self.emit_palette();
        }
        self.ma_preset_emitted = None;
        self.panel.forget_confirmed_source();
        self.publish_source(None);
    }

    #[cfg(feature = "album-palette")]
    fn emit_palette(&mut self) {
        if let Some(frame) = self.ma.take_palette()
            && let Some(socket) = &self.palette_socket
        {
            let _ = socket.send_to(&frame, "/tmp/c3-dbat/frames");
        }
    }

    fn serial_error(&mut self, err: io::Error) {
        eprintln!("mcud: UART: {err}; reopening in one second");
        self.uart = None;
        self.clear_source();
        self.read = Reader::default();
        self.playback_mirror = PlaybackMirror::default();
        self.uart_retry = Instant::now() + Duration::from_secs(1);
    }

    fn report(&mut self, tag: &str, value: i32) {
        self.tx(format!("AXX+{tag}+{value:03}\n").as_bytes());
    }

    fn boot(&mut self) {
        const STEP: Duration = Duration::from_millis(100);
        for command in [
            b"AXX+MCU+RDY\n".as_slice(),
            b"AXX+POW+000\n",
            b"AXX+BOT+DON\n",
            b"AXX+M2S+007\nAXX+M2S+011\n",
        ] {
            self.tx(command);
            std::thread::sleep(STEP);
        }
        for (tag, val) in [
            ("RA0", self.ra0),
            ("STA", self.sta),
            ("WWW", self.www),
            ("ETH", self.eth),
        ] {
            self.report(tag, val);
        }
        std::thread::sleep(STEP * 2);
        self.tx(if self.muted {
            b"AXX+MUT+001\n"
        } else {
            b"AXX+MUT+000\n"
        });
        self.sync_playback_to_mcu(self.mixer.is_some());
        self.sync_volume(Instant::now());
        self.tx(b"AXX+MCU+VER\nAXX+BAT+GET\nAXX+PLM+GET\n");
    }

    fn visible_volume(&self) -> i32 {
        if self.ma_active() {
            self.status.volume.map_or(self.volume, i32::from)
        } else {
            self.volume
        }
    }

    fn ma_active(&self) -> bool {
        self.ma.connected()
            && self.ma.player_id().is_some()
            && self.status.volume.is_some()
            && (self.cfg.ma_owns
                || (self.status.power != Some(false)
                    && matches!(self.status.mode, Some(MaMode::Play | MaMode::Pause))))
    }

    fn ma_transport(&self) -> bool {
        self.ma.connected()
            && self.ma.player_id().is_some()
            && self.status.power != Some(false)
            && matches!(self.status.mode, Some(MaMode::Play | MaMode::Pause))
    }

    fn ma_send(&mut self, cmd: &str) -> bool {
        let connected = self.ma.connected();
        let sent = self.ma.send(cmd).is_ok();
        if connected && !self.ma.connected() {
            self.ma_lost(Instant::now());
        }
        sent
    }

    fn ma_start(&mut self) -> bool {
        if self.ma.player_id().is_none()
            || (!self.cfg.ma_owns && (self.panel.source != Source::Wifi || self.audio_active()))
        {
            return false;
        }
        if self.status.power == Some(false) && !self.ma_send("power 1") {
            return false;
        }
        self.ma_send("button play")
    }

    fn transport(&mut self, transport: Transport, local: bool) -> bool {
        let sent = match transport {
            Transport::Toggle => {
                (self.ma_transport() && self.ma_send(transport.ma_button())) || self.ma_start()
            }
            Transport::Play => {
                (self.ma_transport() && self.ma_send(transport.ma_button())) || self.ma_start()
            }
            _ => (self.cfg.ma_owns || self.ma_transport()) && self.ma_send(transport.ma_button()),
        };
        if sent {
            self.ma_legacy_readback(false);
        } else if local && !self.cfg.ma_owns {
            self.spawn("/usr/bin/player_control.sh", &[transport.local()]);
        }
        sent
    }

    fn spawn(&mut self, path: &str, args: &[&str]) -> bool {
        if self.children.len() < 32 {
            match Command::new(path)
                .args(args)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
            {
                Ok(child) => {
                    self.children.push(child);
                    return true;
                }
                Err(err) if self.cfg.log >= 2 => eprintln!("mcud: {path}: {err}"),
                Err(_) => {}
            }
        }
        false
    }

    fn publish(&self, suffix: &str, body: &str, retained: bool) {
        if let Some(mqtt) = &self.mqtt {
            mqtt.publish(suffix, body, retained);
        }
    }

    fn sensor(&self, name: &str, body: &str) {
        self.publish(&format!("/sensor/{name}"), body, true);
    }

    fn mute(&mut self, enabled: bool, now: Instant) {
        self.user_muted = enabled;
        self.muted = enabled || self.mixer.is_none();
        let target = if self.muted {
            0
        } else if self.ma_active() {
            100
        } else {
            self.volume
        };
        self.ramp(target, now);
        self.tx(if self.muted {
            b"AXX+MUT+001\n"
        } else {
            b"AXX+MUT+000\n"
        });
        self.publish("/player/mute", if self.muted { "ON" } else { "OFF" }, true);
    }

    fn ramp(&mut self, volume: i32, now: Instant) {
        self.mixer_target = volume;
        if let Some(mixer) = &mut self.mixer {
            let _ = mixer.ramp_master(volume as u8, now);
        }
    }

    fn sync_volume(&mut self, now: Instant) {
        let ms = self.clock(now);
        let delay = self.panel.volume_sync_delay(ms);
        if delay != 0 {
            self.volume_sync = Some(now + Duration::from_millis(delay));
        } else {
            self.volume_sync = None;
            if let Some(level) = self.panel.sync_volume(self.visible_volume(), ms, false) {
                self.report("VOL", level);
            }
        }
    }

    fn publish_volume(&mut self, now: Instant) {
        self.publish("/player/volume", &self.visible_volume().to_string(), true);
        self.published_volume_at = Some(now);
        self.volume_publish = None;
    }

    fn visible_changed(&mut self, now: Instant) {
        self.sync_volume(now);
        if let Some(sent) = self
            .published_volume_at
            .filter(|at| now.duration_since(*at) < Duration::from_secs(1))
        {
            self.volume_publish = Some(sent + Duration::from_secs(1));
        } else {
            self.publish_volume(now);
        }
    }

    fn set_volume(&mut self, level: i32, now: Instant) {
        let level = level.clamp(0, 100);
        if self.muted {
            self.mute(false, now);
        }
        if self.ma_active() && self.ma_set_volume(level, now) {
            return;
        }
        self.volume = level;
        self.ramp(level, now);
        self.visible_changed(now);
        self.volume_persist = Some(now + Duration::from_secs(10));
    }

    fn ma_set_volume(&mut self, level: i32, now: Instant) -> bool {
        if self.ma_send(&format!("mixer volume {level}")) {
            self.ma_volume_target = Some((level, now));
            self.ma_legacy_readback(true);
            true
        } else {
            false
        }
    }

    fn ma_legacy_readback(&mut self, volume: bool) {
        let connected = self.ma.connected();
        let _ = self.ma.legacy_readback(volume);
        if connected && !self.ma.connected() {
            self.ma_lost(Instant::now());
        }
    }

    fn adjust_volume(&mut self, steps: i32, now: Instant) {
        if self.ma_active() {
            let base = self.visible_volume();
            if (base == 0 && steps < 0) || (base == 100 && steps > 0) {
                return;
            }
            if self.muted {
                self.mute(false, now);
            }
            let relative = steps * self.cfg.ma_step;
            if self.ma_send(&format!("mixer volume {relative:+}")) {
                let base = self
                    .ma_volume_target
                    .filter(|(_, stamp)| now.duration_since(*stamp) < Duration::from_millis(1500))
                    .map_or(base, |(level, _)| level);
                self.ma_volume_target = Some(((base + relative).clamp(0, 100), now));
                self.ma_legacy_readback(true);
                return;
            }
        }
        let new = self
            .mixer
            .as_mut()
            .and_then(|m| m.step_master(self.volume as u8, steps).ok())
            .map_or(self.volume + steps, i32::from);
        self.set_volume(new, now);
    }

    fn apply_ma(&mut self, next: MaStatus, now: Instant) {
        let old_owner = self.ma_active();
        let old_visible = self.visible_volume();
        let old_volume = self.status.volume;
        if next.snapshot {
            // Unsolicited server snapshots include absence as actual state.
            self.status = next;
            self.ma_volume_target = None;
        } else {
            if next.power.is_some() {
                self.status.power = next.power;
            }
            if next.mode.is_some() {
                self.status.mode = next.mode;
            }
            if let Some(volume) = next.volume {
                let corrected = self
                    .ma_volume_target
                    .filter(|(expected, at)| {
                        now.duration_since(*at) < Duration::from_millis(1500)
                            && *expected == i32::from(volume) + 1
                    })
                    .map_or(volume, |(expected, _)| expected as u8);
                self.status.volume = Some(corrected);
            }
            if next.title.is_some() {
                self.status.title = next.title;
            }
            if next.artist.is_some() {
                self.status.artist = next.artist;
            }
            if next.album.is_some() {
                self.status.album = next.album;
            }
            if next.artwork_url.is_some() {
                self.status.artwork_url = next.artwork_url;
            }
        }
        if let Some(volume) = self.status.volume
            && old_volume != Some(volume)
        {
            self.publish("/player/ma_volume", &volume.to_string(), true);
        }
        let owner = self.ma_active();
        if old_owner != owner {
            if !owner && let Some(level) = self.status.volume {
                self.volume = i32::from(level);
                self.volume_persist = Some(now + Duration::from_secs(10));
            }
            if !self.muted {
                self.ramp(if owner { 100 } else { self.volume }, now);
            }
        }
        if old_visible != self.visible_volume() {
            self.visible_changed(now);
        }
        let playing = if self.panel.source == Source::Wifi && (self.cfg.ma_owns || self.ma_active())
        {
            self.status.mode == Some(MaMode::Play)
                && (!self.status.snapshot || self.status.power != Some(false))
        } else {
            self.audio_active()
        };
        self.set_playing(playing);
        self.metadata();
    }

    fn ma_lost(&mut self, now: Instant) {
        self.ma_preset_emitted = None;
        if self.wrote_meta {
            let _ = persist(META_FILE, b"{\"active\":false}\n");
            self.wrote_meta = false;
            self.last_meta = None;
        }
        if !self.cfg.ma_owns
            && !self.muted
            && let Some(volume) = self.status.volume
        {
            self.volume = i32::from(volume);
            self.ramp(self.volume, now);
            self.volume_persist = Some(now + Duration::from_secs(10));
        }
        self.status = MaStatus::default();
        self.ma_volume_target = None;
        self.visible_changed(now);
        if self.cfg.ma_owns && self.panel.source == Source::Wifi {
            self.set_playing(false);
        }
    }

    fn metadata(&mut self) {
        let missing_event_metadata = self.status.snapshot
            && (self.status.power == Some(false) || self.status.title.is_none());
        if self.panel.source != Source::Wifi
            || !matches!(self.status.mode, Some(MaMode::Play | MaMode::Pause))
            || missing_event_metadata
        {
            if self.wrote_meta {
                let _ = persist(META_FILE, b"{\"active\":false}\n");
                self.wrote_meta = false;
                self.last_meta = None;
            }
            return;
        }
        if self.status.title.as_ref().is_none_or(String::is_empty) {
            return;
        }
        let text = |s: &Option<String>| mqtt::json_string(s.as_deref().unwrap_or_default());
        let meta = format!(
            "{{\"active\":true,\"source\":\"squeeze\",\"title\":\"{}\",\"artist\":\"{}\",\"album\":\"{}\",\"playing\":{},\"artwork\":false,\"artwork_url\":\"{}\"",
            text(&self.status.title),
            text(&self.status.artist),
            text(&self.status.album),
            self.status.mode == Some(MaMode::Play),
            text(&self.status.artwork_url)
        );
        if self.last_meta.as_ref() == Some(&meta) {
            return;
        }
        let wall = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        if persist(
            META_FILE,
            format!("{meta},\"updated\":{wall}}}\n").as_bytes(),
        )
        .is_ok()
        {
            self.last_meta = Some(meta);
            self.wrote_meta = true;
        }
    }

    fn button(&mut self, name: &str, mqtt: bool) {
        if mqtt {
            self.publish(&format!("/button/{name}"), "pressed", false);
        }
        self.effects.push(Event::Button(name.to_owned()));
    }

    fn preset(&mut self, n: u8, announce: bool) -> bool {
        if announce {
            self.button(&format!("preset_{n}"), true);
        }
        self.spawn("/usr/bin/audiopro_preset_handler.sh", &[&n.to_string()])
    }

    fn panel_transport(&mut self, op: Transport, now: Instant) {
        if op == Transport::Toggle
            && self.panel.confirmed_source() == Some(Source::Wifi)
            && self.ma_preset_emitted.is_some_and(|emitted| {
                now.saturating_duration_since(emitted) < RECENT_PRESET_TOGGLE
            })
        {
            // The last MA state can still say stop after submitting a preset.
            // Let MA interpret this physical toggle itself.
            // No second command or power-on if sending the toggle fails.
            if self.ma_send(op.ma_button()) {
                self.ma_legacy_readback(false);
            }
            return;
        }
        self.transport(op, true);
    }

    fn panel_preset(&mut self, n: u8, now: Instant) {
        match panel_preset_route(
            n,
            self.cfg.ma_panel_presets,
            self.cfg.ma_owns,
            self.panel.confirmed_source(),
        ) {
            PanelPresetRoute::MusicAssistant(command) => {
                // KEY+RDY still only acknowledges receipt of a physical key.
                self.submit_ma_preset(command, now);
            }
            PanelPresetRoute::Legacy => {
                self.preset(n, true);
            }
            PanelPresetRoute::Ignore => {}
        }
    }

    fn submit_ma_preset(&mut self, command: &str, now: Instant) -> bool {
        // Only submit on this connection. No wake, other route, or retry on failure.
        if !self.ma.connected() || self.ma.player_id().is_none() || !self.ma_send(command) {
            return false;
        }
        // A submission is not acceptance by the provider or actual playback.
        self.ma_preset_emitted = Some(now);
        true
    }

    fn frame(&mut self, frame: &[u8], now: Instant) {
        let old = self.panel.source;
        let old_confirmed = self.panel.confirmed_source();
        let env = Snapshot {
            sta: self.sta,
            ra0: self.ra0,
            eth: self.eth,
            www: self.www,
            mic: Path::new("/dev/dsp1").exists(),
            visible_volume: self.visible_volume(),
            playing: self.playing,
        };
        if self.cfg.log >= 2 {
            eprintln!("mcud: UART RX: [{}]", String::from_utf8_lossy(frame));
        }
        let ms = self.clock(now);
        let mut actions = std::mem::take(&mut self.actions);
        self.panel.frame(frame, ms, env, &mut actions);
        let confirmed = self.panel.confirmed_source();
        if old_confirmed != confirmed {
            self.ma_preset_emitted = None;
            self.publish_source(confirmed);
        }
        for &action in &actions {
            match action {
                Action::Tx(data) => self.tx(data),
                Action::Report(tag, value) => self.report(tag.as_str(), value),
                Action::Activity => self.last_activity = now,
                Action::Source(source) => {
                    if old == Source::Wifi
                        && self.status.mode == Some(MaMode::Play)
                        && self.ma_transport()
                        && self.ma_send("button pause")
                    {
                        self.ma_legacy_readback(false);
                    }
                    self.sensor("source", source.name());
                    self.effects.push(Event::Source);
                    self.metadata();
                }
                Action::AdjustVolume(steps) => self.adjust_volume(steps, now),
                Action::Button(button) => self.button(&button.name(), button.publish_mqtt()),
                Action::Transport(op) => self.panel_transport(op, now),
                Action::Preset(n) => self.panel_preset(n, now),
                Action::Charge(state) => {
                    self.sensor("charging", if state { "true" } else { "false" });
                    self.effects.push(Event::Battery);
                    self.spawn(
                        "/usr/sbin/iw",
                        &[
                            "dev",
                            "phy0-sta0",
                            "set",
                            "power_save",
                            if state { "off" } else { "on" },
                        ],
                    );
                }
                Action::Battery { percent, alert } => {
                    self.sensor("battery", &percent.to_string());
                    self.effects.push(Event::Battery);
                    let mut line = frame.to_vec();
                    line.push(b'\n');
                    let _ = persist(BATTERY_FILE, &line);
                    if let Some(alert) = alert {
                        self.battery_alert(alert);
                    }
                }
                Action::BatteryAlert(alert) => self.battery_alert(alert),
                Action::Shutdown => self.poweroff = true,
            }
        }
        self.actions = actions;
        if matches!(old_confirmed, Some(Source::Aux | Source::Bluetooth))
            && confirmed == Some(Source::Wifi)
        {
            let connected = self.ma.connected();
            let _ = self.ma.resync(now);
            if connected && !self.ma.connected() {
                self.ma_lost(now);
            }
        }
    }

    fn battery_alert(&self, alert: BatteryAlert) {
        self.sensor(
            "battery_alert",
            if alert == BatteryAlert::Low {
                "low"
            } else {
                "normal"
            },
        );
    }

    fn serial_ready(&mut self, events: libc::c_short, now: Instant) {
        if let Some(uart) = &mut self.uart {
            match uart.ready(events) {
                Ok(bytes) => {
                    for byte in bytes {
                        if self.read.push(byte) {
                            let frame = self.read.frame;
                            if let Some(len) = frame.iter().position(|&b| b == 0) {
                                self.frame(&frame[..len], now);
                            }
                            if self.uart.is_none() || self.poweroff {
                                break;
                            }
                        }
                    }
                }
                Err(err) => self.serial_error(err),
            }
        }
    }

    fn fifo_ready(&mut self, now: Instant) {
        for line in self.fifo.ready().unwrap_or_default() {
            self.last_activity = now;
            if let Some(level) = line
                .strip_prefix("AXX+VOL+")
                .and_then(|v| v.parse::<i32>().ok())
            {
                self.set_volume(level, now);
            } else if line.starts_with("MCU+") {
                self.frame(line.as_bytes(), now);
            } else {
                self.tx(format!("{line}\n").as_bytes());
            }
        }
    }

    fn audio_active(&self) -> bool {
        match self.panel.source {
            Source::Bluetooth if !self.cfg.sleep_in_bt => true,
            Source::Aux if !self.cfg.sleep_in_aux => true,
            Source::Wifi if self.cfg.ma_owns => {
                self.ma.connected() && self.status.mode == Some(MaMode::Play)
            }
            _ => crate::power::pcm_active(),
        }
    }

    fn sync_playback_to_mcu(&mut self, playing: bool) {
        if self.uart.is_some()
            && let Some(message) = self.playback_mirror.update(playing, self.mixer.is_some())
        {
            self.tx(message);
        }
    }

    fn set_playing(&mut self, value: bool) {
        self.sync_playback_to_mcu(value);
        if self.playing != value {
            self.playing = value;
            self.sensor("playing", if value { "true" } else { "false" });
        }
    }

    fn sleep(&mut self, minutes: i32, now: Instant) {
        let minutes = minutes.clamp(0, 240);
        self.sleep_at = (minutes > 0).then(|| now + Duration::from_secs(minutes as u64 * 60));
        self.sleep_left = minutes;
        self.publish("/player/sleep", &minutes.to_string(), true);
    }

    fn uplink(&self) -> &'static str {
        match (self.net, self.eth) {
            (1, 1) => "eth",
            (1, _) => "wifi",
            (-1, _) => "unknown",
            _ => "offline",
        }
    }

    fn state_snapshot(&mut self, now: Instant) {
        self.sensor("battery", &self.panel.battery_pct.to_string());
        self.sensor(
            "charging",
            if self.panel.charging { "true" } else { "false" },
        );
        self.sensor(
            "battery_alert",
            if self.panel.battery_pct <= 15 {
                "low"
            } else {
                "normal"
            },
        );
        self.sensor("source", self.panel.source.name());
        self.sensor("playing", if self.playing { "true" } else { "false" });
        self.sensor("uplink", self.uplink());
        self.publish("/player/mute", if self.muted { "ON" } else { "OFF" }, true);
        let ma_level = self.status.volume.or_else(|| {
            (!self.ma.connected()).then_some(())?;
            self.mixer.as_mut()?.get_pct(c"Slimproto").ok()
        });
        if let Some(level) = ma_level {
            self.publish("/player/ma_volume", &level.to_string(), true);
        }
        self.publish_volume(now);
        self.publish("/player/sleep", &self.sleep_left.to_string(), true);
    }

    fn mqtt_event(&mut self, event: mqtt::Event, now: Instant) {
        match event {
            mqtt::Event::Connected => {
                if let Some(mqtt) = &self.mqtt {
                    mqtt.discovery();
                }
                self.state_snapshot(now);
            }
            mqtt::Event::Command(topic, payload) => {
                let Some(suffix) = self.mqtt.as_ref().and_then(|m| m.command_suffix(&topic)) else {
                    return;
                };
                self.last_activity = now;
                match suffix {
                    "/player/command" => self.mqtt_command(&payload, now),
                    "/player/volume/set" => {
                        if let Ok(v) = payload.parse() {
                            self.set_volume(v, now);
                        }
                    }
                    "/player/mute/set" => self.mute(payload.eq_ignore_ascii_case("ON"), now),
                    "/player/ma_volume/set" => {
                        if let Ok(level) = payload.parse::<i32>() {
                            let level = level.clamp(0, 100);
                            if !self.ma_set_volume(level, now)
                                && let Some(mixer) = &mut self.mixer
                            {
                                let _ = mixer.set_pct(c"Slimproto", level as u8);
                            }
                        }
                    }
                    "/player/sleep/set" => {
                        if let Ok(v) = payload.parse() {
                            self.sleep(v, now);
                        }
                    }
                    _ => {}
                }
            }
        }
    }

    fn mqtt_command(&mut self, cmd: &str, now: Instant) {
        let cmd = cmd.to_ascii_uppercase();
        match cmd.as_str() {
            "MUTE" => self.mute(true, now),
            "UNMUTE" => self.mute(false, now),
            "VOLUP" => self.adjust_volume(1, now),
            "VOLDOWN" => self.adjust_volume(-1, now),
            "TOGGLE" => {
                self.transport(Transport::Toggle, true);
            }
            "PLAY" => {
                self.transport(Transport::Play, true);
            }
            "PAUSE" => {
                self.transport(Transport::Pause, true);
            }
            "NEXT" => {
                self.transport(Transport::Next, true);
            }
            "PREV" => {
                self.transport(Transport::Prev, true);
            }
            "STOP" => {
                if self.ma_active() && self.ma_send("mode stop") {
                    self.ma_legacy_readback(false);
                } else if !self.cfg.ma_owns {
                    self.spawn("/usr/bin/player_control.sh", &["stop"]);
                }
            }
            "REBOOT" => {
                self.spawn("/sbin/reboot", &[]);
            }
            "POWEROFF" => self.poweroff = true,
            _ => {
                if let Some(n) = cmd
                    .strip_prefix("PRESET")
                    .and_then(|s| s.parse::<u8>().ok())
                    .filter(|n| (1..=4).contains(n))
                {
                    self.preset(n, false);
                }
            }
        }
    }

    fn mixer_ready(&mut self, now: Instant) {
        let ma_owned = self.ma_active();
        let Some(mixer) = &mut self.mixer else { return };
        if mixer.handle_events().is_err() {
            return;
        }
        let visible = (!mixer.ramping() && !self.muted)
            .then(|| mixer.get_master().ok())
            .flatten();
        let local = (!self.ma.connected())
            .then(|| mixer.get_pct(c"Slimproto").ok())
            .flatten();
        if let Some(level) = local {
            self.publish("/player/ma_volume", &level.to_string(), true);
        }
        if let Some(level) = visible
            .map(i32::from)
            .filter(|level| *level != self.mixer_target)
        {
            if ma_owned {
                self.ramp(100, now);
            } else {
                self.mixer_target = level;
                self.volume = level;
                self.visible_changed(now);
                self.volume_persist = Some(now + Duration::from_secs(10));
            }
        }
    }

    fn tick(&mut self, stall: &mut crate::power::Stall, now: Instant) {
        if self.uart.is_none() && now >= self.uart_retry {
            match Uart::open(Path::new(TTY)) {
                Ok(uart) => {
                    self.uart = Some(uart);
                    self.tx(b"AXX+MCU+RDY\nAXX+MCU+VER\nAXX+PLM+GET\n");
                    self.sync_playback_to_mcu(self.playing);
                }
                Err(err) => self.serial_error(err),
            }
        }
        let ma_was_connected = self.ma.connected();
        if let Err(error) = self.ma.tick(now)
            && self.cfg.ma_event_status
            && self.cfg.log >= 2
        {
            eprintln!("mcud: MA event status: {error}");
        }
        #[cfg(feature = "album-palette")]
        {
            self.ma.palette_tick(
                self.source_lease.is_some() && self.panel.confirmed_source() == Some(Source::Wifi),
                now,
            );
            self.emit_palette();
        }
        if ma_was_connected && !self.ma.connected() {
            self.ma_lost(now);
        }
        if let Some(mqtt) = &mut self.mqtt {
            mqtt.tick(now);
        }
        if let Some(mixer) = &mut self.mixer {
            let _ = mixer.tick(now);
        }
        if self.volume_persist.is_some_and(|at| now >= at) {
            let line = format!("{}\n", self.volume);
            if read_state(VOLUME_FILE).ok().as_deref() != Some(line.as_bytes())
                && let Err(err) = persist(VOLUME_FILE, line.as_bytes())
            {
                eprintln!("mcud: persisting volume: {err}");
            }
            self.volume_persist = None;
        }
        if self.volume_sync.is_some_and(|at| now >= at) {
            self.sync_volume(now);
        }
        if self.volume_publish.is_some_and(|at| now >= at) {
            self.publish_volume(now);
        }
        self.children
            .retain_mut(|child| matches!(child.try_wait(), Ok(None)));

        if now < self.next_tick {
            return;
        }
        self.next_tick = now + Duration::from_secs(5);
        if self.mixer.is_none() {
            let target = if self.user_muted {
                0
            } else if self.ma_active() {
                100
            } else {
                self.volume
            };
            if let Ok(mixer) = init_mixer(target) {
                self.mixer = Some(mixer);
                self.mixer_target = target;
                self.mute(self.user_muted, now);
            }
        }
        if self.watchdog.is_none() {
            self.watchdog = Watchdog::open(Path::new(WDT)).ok();
        }
        if let Some(watchdog) = &mut self.watchdog {
            let _ = watchdog.ping();
        }
        let active = self.audio_active();
        let has_route = default_route().is_some();
        if self.cfg.keepalive > 0
            && !self.panel.charging
            && now.duration_since(self.last_keepalive)
                >= Duration::from_secs(self.cfg.keepalive.into())
        {
            self.last_keepalive = now;
            if self.cfg.auto_sleep == 0 || has_route || self.panel.source != Source::Wifi || active
            {
                self.tx(b"AXX+POW+000\n");
            }
        }
        if active {
            self.last_activity = now;
        }
        let playing = if self.panel.source == Source::Wifi && (self.cfg.ma_owns || self.ma_active())
        {
            self.status.mode == Some(MaMode::Play)
                && (!self.status.snapshot || self.status.power != Some(false))
        } else {
            active
        };
        self.set_playing(playing);

        if let Some(deadline) = self.sleep_at {
            if now >= deadline {
                self.sleep(0, now);
                self.poweroff = true;
            } else {
                let left = deadline.duration_since(now).as_secs().div_ceil(60) as i32;
                if left != self.sleep_left {
                    self.sleep_left = left;
                    self.publish("/player/sleep", &left.to_string(), true);
                }
            }
        }
        if has_route {
            self.no_network_since = None;
        } else {
            self.no_network_since.get_or_insert(now);
        }
        if !self.panel.charging && !active {
            if self.cfg.auto_sleep != 0
                && now.duration_since(self.last_activity).as_secs()
                    >= u64::from(self.cfg.auto_sleep) * 60
            {
                self.poweroff = true;
            }
            if self.cfg.sleep_on_no_network
                && self.panel.source == Source::Wifi
                && self.no_network_since.is_some_and(|since| {
                    now.duration_since(since).as_secs()
                        >= u64::from(self.cfg.no_network_minutes) * 60
                })
            {
                self.poweroff = true;
            }
        }
        self.recover_stall(stall.poll(self.clock(now) / 1000));
        if let Some(mixer) = &mut self.mixer {
            crate::power::for_abandoned_ducks(|name| {
                if let Ok(name) = std::ffi::CString::new(name)
                    && mixer.get_pct(&name).is_ok_and(|pct| pct < 100)
                {
                    let _ = mixer.set_pct(&name, 100);
                }
            });
        }
    }

    fn recover_stall(&mut self, action: Option<crate::power::StallAction>) {
        use crate::power::StallAction;
        match action {
            Some(StallAction::Recover {
                service,
                owner,
                attempt,
            }) => {
                eprintln!("mcud: stalled ALSA stream: {service}, attempt {attempt}");
                if owner > 1 {
                    // SAFETY: owner was looked up by the stall detector from the ALSA status.
                    unsafe { libc::kill(owner, libc::SIGCONT) };
                }
                self.spawn("/bin/sh", &["-c",
                    r#"/etc/init.d/"$1" stop; i=0; while [ "$i" -lt 15 ] && ! grep -q closed "$2"; do sleep 1; i=$((i+1)); done; /etc/init.d/"$1" start"#,
                    "mcud", service, crate::power::PCM_STATUS_PATH]);
            }
            Some(StallAction::Unknown { tid }) => {
                eprintln!("mcud: stalled ALSA stream: unknown owner {tid}")
            }
            Some(StallAction::Exhausted) => {
                eprintln!("mcud: stalled ALSA stream: recovery exhausted")
            }
            None => {}
        }
    }

    fn shutdown(&mut self) {
        const STEP: Duration = Duration::from_millis(50);
        self.clear_source();
        self.source_lease = None;
        if self.poweroff {
            let _ = Command::new("killall")
                .args(["-TERM", "librespot", "shairport-sync", "squeezelite"])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
            std::thread::sleep(STEP * 4);
            self.tx(b"AXX+PLY+000\n");
            std::thread::sleep(STEP);
        }
        self.tx(b"AXX+MUT+001\n");
        std::thread::sleep(STEP * 2);
        if self.poweroff {
            self.tx(b"AXX+POW+OFF\n");
            std::thread::sleep(STEP * 3);
            drop(self.mqtt.take());
        }
        if let Some(watchdog) = self.watchdog.take() {
            let _ = watchdog.disarm();
        }
        if self.poweroff {
            // SAFETY: sync flushes committed filesystem writes before orderly shutdown.
            unsafe { libc::sync() };
            let _ = Command::new("/sbin/poweroff").status();
        }
    }

    fn poll_entries(
        &self,
        bus: Option<&Ubus>,
        poll: &mut Vec<libc::pollfd>,
        source: &mut Vec<Input>,
    ) {
        poll.clear();
        source.clear();
        let mut add = |fd, interests, input| {
            poll.push(libc::pollfd {
                fd,
                events: interests,
                revents: 0,
            });
            source.push(input);
        };
        if let Some(uart) = &self.uart {
            add(uart.fd(), uart.poll_events(), Input::Uart);
        }
        add(self.fifo.fd(), libc::POLLIN, Input::Fifo);
        if let Some(fd) = self.ma.fd() {
            add(fd, self.ma.poll_events(), Input::Ma);
        }
        if let Some(mqtt) = &self.mqtt
            && let Some(fd) = mqtt.fd()
        {
            add(fd, mqtt.interests(), Input::Mqtt);
        }
        if let Some(bus) = bus
            && bus.fd() >= 0
        {
            add(bus.fd(), libc::POLLIN, Input::Ubus);
        }
        if let Some(mixer) = &self.mixer
            && let Ok(fds) = mixer.poll_fds()
        {
            for fd in fds {
                add(fd.fd, fd.events, Input::Mixer);
            }
        }
    }

    fn ready(&mut self, input: Input, events: libc::c_short, now: Instant) {
        match input {
            Input::Uart => self.serial_ready(events, now),
            Input::Fifo => self.fifo_ready(now),
            Input::Ma => {
                let was_connected = self.ma.connected();
                match self.ma.ready(events, now) {
                    Ok(updates) => {
                        for update in updates {
                            self.apply_ma(update, now);
                        }
                    }
                    Err(error) if self.cfg.ma_event_status && self.cfg.log >= 2 => {
                        eprintln!("mcud: MA event status: {error}");
                    }
                    Err(_) => {}
                }
                #[cfg(feature = "album-palette")]
                self.emit_palette();
                if was_connected && !self.ma.connected() {
                    self.ma_lost(now);
                }
            }
            Input::Mqtt => {
                if let Some(mqtt) = &mut self.mqtt {
                    mqtt.ready(events);
                }
            }
            Input::Mixer => self.mixer_ready(now),
            Input::Ubus => {}
        }
    }
}

#[path = "rpc.rs"]
mod rpc;

fn default_route() -> Option<String> {
    crate::power::default_route_iface()
}

fn init_mixer(level: i32) -> io::Result<Mixer> {
    for (name, err) in Mixer::probe_pcms() {
        eprintln!("mcud: ALSA {name}: {err}");
    }
    let mut mixer = Mixer::open()?;
    for &control in crate::mixer::DUCK_CONTROLS {
        let _ = mixer.set_pct(control, 100);
    }
    mixer.set_master(level as u8)?;
    Ok(mixer)
}

fn read_state(path: &str) -> io::Result<Vec<u8>> {
    use std::io::Read as _;
    use std::os::unix::fs::OpenOptionsExt as _;
    let file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
        .open(path)?;
    if !file.metadata()?.is_file() {
        return Err(io::Error::other("state file is not regular"));
    }
    let mut bytes = Vec::new();
    file.take(128).read_to_end(&mut bytes)?;
    Ok(bytes)
}

fn update_source_mirror(source: Option<Source>) {
    // This text file is a legacy web UI interface, not proof the MCU is online.
    let bytes = match source {
        Some(Source::Wifi) => b"wifi\n".as_slice(),
        Some(Source::Bluetooth) => b"bluetooth\n",
        Some(Source::Aux) => b"aux\n",
        None => b"unknown\n",
    };
    let _ = persist(SOURCE_FILE, bytes);
}

#[cfg(feature = "album-palette")]
fn configure_palette(
    mut ma: MaClient,
    cfg: &Config,
    now: Instant,
) -> (MaClient, Option<std::os::unix::net::UnixDatagram>) {
    use crate::palette::{Client, Key, PushClient};
    use std::os::unix::net::UnixDatagram;

    // A configured push client never falls back to legacy palette requests.
    let socket = (|| {
        if !cfg.ma_owns || (cfg.ma_palette_push && !cfg.ma_event_status) {
            return None;
        }
        let key = Key::load(Path::new("/etc/mcud-palette.key")).ok()?;
        let socket = UnixDatagram::unbound().ok()?;
        socket.set_nonblocking(true).ok()?;
        if cfg.ma_palette_push {
            ma.set_palette_push(PushClient::new(key));
        } else {
            ma.set_palette(Client::new(key, now));
        }
        Some(socket)
    })();
    (ma, socket)
}

fn persist(path: &str, bytes: &[u8]) -> io::Result<()> {
    use std::io::Write as _;
    let temp = format!("{path}.mcud-{}", std::process::id());
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&temp)?;
    let result = file.write_all(bytes).and_then(|()| fs::rename(&temp, path));
    if result.is_err() {
        let _ = fs::remove_file(temp);
    }
    result
}

pub(crate) fn run(config: Config) -> io::Result<()> {
    // SAFETY: handler only sets one atomic, and pipe failures are handled as I/O errors.
    unsafe {
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
        libc::signal(libc::SIGINT, stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGTERM, stop as *const () as libc::sighandler_t);
    }
    let mut daemon = Daemon::open(config)?;
    let mut bus = Ubus::open()
        .inspect_err(|err| eprintln!("mcud: {err}"))
        .ok();
    daemon.boot();
    let mut bus_retry = Instant::now() + Duration::from_secs(2);
    let mut poll = Vec::with_capacity(12);
    let mut inputs = Vec::with_capacity(12);
    let mut stall = crate::power::Stall::default();
    let result = loop {
        if STOP.load(Ordering::Relaxed) || daemon.poweroff {
            break Ok(());
        }
        let now = Instant::now();
        daemon.tick(&mut stall, now);
        if daemon.poweroff {
            break Ok(());
        }
        if bus.is_none() && now >= bus_retry {
            bus = Ubus::open().ok();
            bus_retry = now + Duration::from_secs(2);
        }
        daemon.poll_entries(bus.as_ref(), &mut poll, &mut inputs);
        let timeout = daemon
            .mixer
            .as_ref()
            .and_then(Mixer::next_tick)
            .map_or(200, |at| {
                (at.saturating_duration_since(now).as_millis() + 1).min(200) as libc::c_int
            });
        // SAFETY: the initialized pollfd slice is stable for the duration of poll.
        let rc = unsafe { libc::poll(poll.as_mut_ptr(), poll.len() as libc::nfds_t, timeout) };
        if rc < 0 {
            let err = io::Error::last_os_error();
            if err.kind() == io::ErrorKind::Interrupted {
                continue;
            }
            break Err(err);
        }
        let now = Instant::now();
        for (input, fd) in inputs.iter().zip(&poll) {
            if fd.revents != 0 {
                daemon.ready(*input, fd.revents, now);
            }
            if daemon.poweroff {
                break;
            }
        }
        if daemon.poweroff {
            break Ok(());
        }
        while let Some(event) = daemon.mqtt.as_mut().and_then(Mqtt::next_event) {
            daemon.mqtt_event(event, now);
            if daemon.poweroff {
                break;
            }
        }
        if daemon.poweroff {
            break Ok(());
        }
        if let Some(bus) = &mut bus {
            bus.drain(&mut |rpc, args, reply| {
                if daemon.poweroff {
                    ubus::NOT_FOUND
                } else {
                    daemon.rpc(rpc, args, reply, now)
                }
            });
            for event in daemon.effects.drain(..) {
                match event {
                    Event::Button(button) => {
                        bus.event(c"mcud.button", |r| r.text(c"button", &button))
                    }
                    Event::Battery => bus.event(c"mcud.battery", |r| {
                        r.int(c"battery", daemon.panel.battery_pct);
                        r.bool(c"charging", daemon.panel.charging);
                    }),
                    Event::Source => bus.event(c"mcud.source", |r| {
                        r.text(c"source", daemon.panel.source.name())
                    }),
                }
            }
        } else {
            daemon.effects.clear();
        }
        if bus.as_ref().is_some_and(Ubus::failed) {
            bus = None;
            // SAFETY: uloop_done can restore SIGPIPE; writes still need I/O errors.
            unsafe { libc::signal(libc::SIGPIPE, libc::SIG_IGN) };
            bus_retry = now + Duration::from_secs(2);
        }
    };
    daemon.shutdown();
    result
}

#[cfg(test)]
mod tests {
    use super::PlaybackMirror;

    #[test]
    fn absent_mixer_keeps_play_off_and_recovery_resyncs_wire_state() {
        let mut mcu = PlaybackMirror::default();
        assert_eq!(mcu.update(true, false), Some(b"AXX+PLY+000\n".as_slice()));
        assert_eq!(mcu.update(true, false), None);
        assert_eq!(mcu.update(true, true), Some(b"AXX+PLY+001\n".as_slice()));
        assert_eq!(mcu.update(true, true), None);
        assert_eq!(mcu.update(false, true), Some(b"AXX+PLY+000\n".as_slice()));
        assert_eq!(
            PlaybackMirror::default().update(true, true),
            Some(b"AXX+PLY+001\n".as_slice())
        );
    }
}
