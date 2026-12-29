use std::borrow::Cow;

const DEBOUNCE_MS: u64 = 120;
const VOL_ECHO_MS: u64 = 400;
const VOL_DEFER_MS: u64 = 1500;
const VOL_COLD_SETTLE_MS: u64 = 5000;
const VOL_STEP: i32 = 2;
const VOL_KEY_MAX_DELTA: i32 = 10;
const BAT_LOW: i32 = 15;
const BAT_RECOVERED: i32 = 20;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) enum Source {
    #[default]
    Wifi,
    Bluetooth,
    Aux,
}

impl Source {
    pub(crate) fn plm_code(self) -> i32 {
        match self {
            Self::Wifi => 0,
            Self::Bluetooth => 6,
            Self::Aux => 5,
        }
    }

    pub(crate) fn name(self) -> &'static str {
        match self {
            Self::Wifi => "wifi",
            Self::Bluetooth => "bluetooth",
            Self::Aux => "aux",
        }
    }

    fn from_plm(code: i32) -> Option<Self> {
        match code {
            0 => Some(Self::Wifi),
            6 => Some(Self::Bluetooth),
            5 | 12 => Some(Self::Aux),
            _ => None,
        }
    }
}

#[derive(Default)]
pub(crate) struct PlaybackMirror(Option<(bool, bool)>);

impl PlaybackMirror {
    pub(crate) fn playing(&self) -> bool {
        self.0.is_some_and(|(playing, _)| playing)
    }

    pub(crate) fn update(
        &mut self,
        playing: bool,
        mixer_ready: bool,
        wake_wifi: bool,
    ) -> Option<&'static [u8]> {
        let wire = playing && mixer_ready;
        let state = (wire, wire && wake_wifi);
        if self.0.replace(state) == Some(state) {
            None
        } else if wire && wake_wifi {
            // The amplifier can be in standby while the network player is online.
            Some(b"AXX+POW+000\nAXX+PLY+001\n")
        } else if wire {
            Some(b"AXX+PLY+001\n")
        } else {
            Some(b"AXX+PLY+000\n")
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum PanelPresetRoute {
    Legacy,
    Ignore,
    MusicAssistant(&'static str),
}

/// An enabled Wi-Fi slot is exclusive. Never fall back on MA errors.
pub(crate) fn panel_preset_route(
    slot: u8,
    enabled_slots: u8,
    ma_owns: bool,
    confirmed_source: Option<Source>,
) -> PanelPresetRoute {
    use PanelPresetRoute::{Ignore, Legacy, MusicAssistant};

    const BUTTONS: [&str; 4] = [
        "button c3_preset_1",
        "button c3_preset_2",
        "button c3_preset_3",
        "button c3_preset_4",
    ];
    let Some(index) = slot.checked_sub(1).map(usize::from) else {
        return Ignore;
    };
    let Some(button) = BUTTONS.get(index) else {
        return Ignore;
    };
    if !ma_owns || enabled_slots & (1 << index) == 0 {
        return Legacy;
    }
    match confirmed_source {
        Some(Source::Wifi) => MusicAssistant(button),
        Some(Source::Bluetooth | Source::Aux) => Legacy,
        None => Ignore,
    }
}

/// A remote RPC must never inherit the physical panel's local fallback.
pub(crate) fn rpc_preset_route(
    slot: u8,
    enabled_slots: u8,
    ma_owns: bool,
    standalone_preset_rpc: bool,
    confirmed_source: Option<Source>,
) -> PanelPresetRoute {
    if ma_owns {
        match panel_preset_route(slot, enabled_slots, true, confirmed_source) {
            route @ PanelPresetRoute::MusicAssistant(_) => route,
            _ => PanelPresetRoute::Ignore,
        }
    } else if standalone_preset_rpc && (1..=4).contains(&slot) {
        PanelPresetRoute::Legacy
    } else {
        PanelPresetRoute::Ignore
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Button {
    PlayPause,
    Resume,
    Pause,
    Prev,
    Next,
    VolUp,
    VolDown,
    Source,
    Bluetooth,
    PresetHold(u8),
}

impl Button {
    pub(crate) fn name(self) -> Cow<'static, str> {
        Cow::Borrowed(match self {
            Self::PlayPause => "play_pause",
            Self::Resume => "resume",
            Self::Pause => "pause",
            Self::Prev => "prev",
            Self::Next => "next",
            Self::VolUp => "vol_up",
            Self::VolDown => "vol_down",
            Self::Source => "source",
            Self::Bluetooth => "bluetooth",
            Self::PresetHold(1) => "preset_1_hold",
            Self::PresetHold(2) => "preset_2_hold",
            Self::PresetHold(3) => "preset_3_hold",
            Self::PresetHold(4) => "preset_4_hold",
            Self::PresetHold(_) => "preset_hold",
        })
    }

    pub(crate) fn publish_mqtt(self) -> bool {
        matches!(
            self,
            Self::PlayPause | Self::Source | Self::Bluetooth | Self::PresetHold(_)
        )
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Transport {
    Toggle,
    Play,
    Pause,
    Prev,
    Next,
}

impl Transport {
    pub(crate) fn ma_button(self) -> &'static str {
        match self {
            Self::Toggle => "button play_pause",
            Self::Play => "button play",
            Self::Pause => "button pause",
            Self::Prev => "button rew",
            Self::Next => "button fwd",
        }
    }

    pub(crate) fn local(self) -> &'static str {
        match self {
            Self::Toggle => "toggle",
            Self::Play => "play",
            Self::Pause => "pause",
            Self::Prev => "prev",
            Self::Next => "next",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Tag {
    Sta,
    Ra0,
    Eth,
    Www,
    Mic,
    Vol,
    Plm,
}

impl Tag {
    pub(crate) fn as_str(self) -> &'static str {
        match self {
            Self::Sta => "STA",
            Self::Ra0 => "RA0",
            Self::Eth => "ETH",
            Self::Www => "WWW",
            Self::Mic => "MIC",
            Self::Vol => "VOL",
            Self::Plm => "PLM",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum BatteryAlert {
    Low,
    Normal,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Action {
    Tx(&'static [u8]),
    Report(Tag, i32),
    Activity,
    Source(Source),
    AdjustVolume(i32),
    Button(Button),
    Transport(Transport),
    Preset(u8),
    Charge(bool),
    Battery {
        percent: i32,
        alert: Option<BatteryAlert>,
    },
    BatteryAlert(BatteryAlert),
    Shutdown,
}

#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct Snapshot {
    pub(crate) sta: i32,
    pub(crate) ra0: i32,
    pub(crate) eth: i32,
    pub(crate) www: i32,
    pub(crate) mic: bool,
    pub(crate) visible_volume: i32,
    pub(crate) playing: bool,
}

pub(crate) struct Panel {
    pub(crate) source: Source,
    confirmed_source: Option<Source>,
    pub(crate) charging: bool,
    pub(crate) charging_known: bool,
    pub(crate) standby: Option<bool>,
    pub(crate) battery_pct: i32,
    pub(crate) version: String,
    counter: Option<i32>,
    pre_tx_counter: Option<i32>,
    last_vol_tx: Option<u64>,
    cold_volume_start: Option<u64>,
    last_panel_vol: Option<u64>,
    last_key: Option<u64>,
    last_toggle: Option<u64>,
}

impl Default for Panel {
    fn default() -> Self {
        Self {
            source: Source::Wifi,
            confirmed_source: None,
            charging: false,
            charging_known: false,
            standby: None,
            battery_pct: 100,
            version: String::new(),
            counter: None,
            pre_tx_counter: None,
            last_vol_tx: None,
            cold_volume_start: None,
            last_panel_vol: None,
            last_key: None,
            last_toggle: None,
        }
    }
}

fn decimal(s: &str) -> Option<i32> {
    if !s.as_bytes().iter().all(u8::is_ascii_digit) {
        return None;
    }
    s.parse().ok()
}

fn percentage(s: &str) -> Option<i32> {
    decimal(s).filter(|n| *n <= 100)
}

fn within(last: Option<u64>, now: u64, window: u64) -> bool {
    last.is_some_and(|then| now.saturating_sub(then) < window)
}

fn debounce(last: &mut Option<u64>, now: u64) -> bool {
    if within(*last, now, DEBOUNCE_MS) {
        return true;
    }
    *last = Some(now);
    false
}

impl Panel {
    pub(crate) fn forget_confirmed_source(&mut self) {
        self.confirmed_source = None;
    }

    pub(crate) fn confirmed_source(&self) -> Option<Source> {
        self.confirmed_source
    }

    fn source_hint(&mut self, source: Source, out: &mut Vec<Action>) {
        if self.confirmed_source.is_some_and(|known| known != source) {
            self.forget_confirmed_source();
        }
        self.adopt(source, out);
    }

    pub(crate) fn restore_battery(&mut self, frame: &[u8]) -> bool {
        let Some(percent) = std::str::from_utf8(frame)
            .ok()
            .and_then(|frame| frame.strip_prefix("MCU+BAT+"))
            .and_then(|suffix| percentage(suffix.trim_ascii_end()))
        else {
            return false;
        };
        self.battery_pct = percent;
        true
    }

    pub(crate) fn sync_volume(&mut self, volume: i32, now_ms: u64, force: bool) -> Option<i32> {
        let even = (volume.clamp(0, 100) / VOL_STEP) * VOL_STEP;
        if !force && self.counter == Some(even) {
            return None;
        }
        self.pre_tx_counter = self.counter;
        self.counter = Some(even);
        self.last_vol_tx = Some(now_ms);
        Some(even)
    }

    pub(crate) fn defer_cold_volume_sync(&mut self, now_ms: u64) {
        self.cold_volume_start = Some(now_ms);
    }

    pub(crate) fn volume_sync_delay(&self, now_ms: u64) -> u64 {
        let panel = self
            .last_panel_vol
            .map_or(0, |t| VOL_DEFER_MS.saturating_sub(now_ms.saturating_sub(t)));
        let boot = self.cold_volume_start.map_or(0, |t| {
            VOL_COLD_SETTLE_MS.saturating_sub(now_ms.saturating_sub(t))
        });
        panel.max(boot)
    }

    pub(crate) fn frame(
        &mut self,
        frame: &[u8],
        now_ms: u64,
        env: Snapshot,
        out: &mut Vec<Action>,
    ) {
        out.clear();
        if !frame.is_ascii() {
            return;
        }
        let Some(cmd) = std::str::from_utf8(frame)
            .ok()
            .and_then(|frame| frame.strip_prefix("MCU+"))
        else {
            return;
        };

        use Action::{Report, Tx};
        let reply = match cmd {
            "STA+GET" => Report(Tag::Sta, env.sta),
            "RA0+GET" => Report(Tag::Ra0, env.ra0),
            "ETH+GET" => Report(Tag::Eth, env.eth),
            "WWW+GET" => Report(Tag::Www, env.www),
            "MIC+GET" => Report(Tag::Mic, i32::from(env.mic)),
            "VOL+GET" => {
                let Some(even) = self.sync_volume(env.visible_volume, now_ms, true) else {
                    return;
                };
                Report(Tag::Vol, even)
            }
            "PLM+GET" => Report(Tag::Plm, self.source.plm_code()),
            "SLV+CHK" | "SLV+GET" => Tx(b"AXX+SLV+NOT\n"),
            "PLY+GET" if env.playing => Tx(b"AXX+PLY+001\n"),
            "PLY+GET" => Tx(b"AXX+PLY+000\n"),
            _ => {
                self.event(cmd, now_ms, out);
                return;
            }
        };
        out.push(reply);
    }

    fn event(&mut self, cmd: &str, now: u64, out: &mut Vec<Action>) {
        use Action::{Activity, Tx};

        if let Some(version) = cmd.strip_prefix("VER+") {
            self.version.clear();
            self.version.push_str(&version[..version.len().min(15)]);
        } else if let Some(code) = cmd.strip_prefix("PLM+") {
            if let Some(value) = decimal(code) {
                let source = Source::from_plm(value);
                self.confirmed_source = if code.len() == 3 { source } else { None };
                if let Some(source) = source {
                    self.adopt(source, out);
                }
            }
        } else if let Some(level) = cmd.strip_prefix("VOL+") {
            if let Some(level) = percentage(level) {
                self.volume_report(level, now, out);
            }
        } else if matches!(cmd, "PLY+PUS" | "KEY+PLPA") {
            if !debounce(&mut self.last_toggle, now) {
                self.transport(Button::PlayPause, Transport::Toggle, out);
            }
        } else if let Some(key) = cmd.strip_prefix("KEY+") {
            if !debounce(&mut self.last_key, now) {
                out.push(Activity);
                Self::key(key, out);
            }
        } else if let Some(preset) = cmd.strip_prefix("PRE+").and_then(decimal) {
            Self::hold_preset(preset, out);
        } else {
            match cmd {
                "M2S+011" => {
                    self.source_hint(Source::Wifi, out);
                    out.extend([Tx(b"AXX+M2S+007\n"), Tx(b"AXX+M2S+011\n")]);
                }
                "M2S+012" => self.source_hint(Source::Bluetooth, out),
                "M2S+013" => self.source_hint(Source::Aux, out),
                "S2M+011" => out.extend([Tx(b"AXX+S2M+007\n"), Tx(b"AXX+S2M+011\n")]),
                "M2S+008" | "S2M+008" => out.extend([Activity, Tx(b"AXX+POW+000\n")]),
                "BAT++ON" | "BAT+ON" => self.charge(true, out),
                "BAT+OFF" => self.charge(false, out),
                "BAT+LOW" => out.push(Action::BatteryAlert(BatteryAlert::Low)),
                "PLY-PLA" => self.transport(Button::Resume, Transport::Play, out),
                "PLY-PUS" => self.transport(Button::Pause, Transport::Pause, out),
                "PLY+PRV" => self.transport(Button::Prev, Transport::Prev, out),
                "PLY+NXT" => self.transport(Button::Next, Transport::Next, out),
                "POW+SAV" => self.standby = Some(true),
                "POW+RES" => self.standby = Some(false),
                "POW+OFF" => out.push(Action::Shutdown),
                // PLY-STP is an Alexa cancel on this MCU, not a transport key.
                _ => {
                    if let Some(percent) = cmd.strip_prefix("BAT+").and_then(percentage) {
                        self.battery_report(percent, out);
                    }
                }
            }
        }
    }

    fn adopt(&mut self, source: Source, out: &mut Vec<Action>) {
        if self.source != source {
            self.source = source;
            out.extend([Action::Activity, Action::Source(source)]);
        }
    }

    fn transport(&self, button: Button, command: Transport, out: &mut Vec<Action>) {
        out.extend([Action::Activity, Action::Button(button)]);
        if self.source == Source::Wifi {
            out.push(Action::Transport(command));
        }
    }

    fn volume_report(&mut self, level: i32, now: u64, out: &mut Vec<Action>) {
        // A late pre-write echo used to undo the last physical volume step.
        if within(self.last_vol_tx, now, VOL_ECHO_MS)
            && (self.counter == Some(level) || self.pre_tx_counter == Some(level))
        {
            return;
        }
        let old = self.counter.replace(level);
        // The cold handshake can restore the panel's own volume after the first echo.
        if within(self.cold_volume_start, now, VOL_COLD_SETTLE_MS) {
            return;
        }
        let delta = old.map_or(0, |old| level - old);

        // A large jump is the MCU restoring another source's own stored level.
        if delta == 0 || delta.abs() > VOL_KEY_MAX_DELTA {
            return;
        }
        self.last_panel_vol = Some(now);
        let steps = ((delta.abs() + 1) / VOL_STEP) * delta.signum();
        out.push(Action::Activity);
        Self::volume_button(steps, out);
    }

    fn volume_button(steps: i32, out: &mut Vec<Action>) {
        let button = if steps > 0 {
            Button::VolUp
        } else {
            Button::VolDown
        };
        out.extend([Action::AdjustVolume(steps), Action::Button(button)]);
    }

    fn key(key: &str, out: &mut Vec<Action>) {
        match key {
            "VOL+" => Self::volume_button(1, out),
            "VOL-" => Self::volume_button(-1, out),
            "SRC" | "WIFI" | "AUX" => out.push(Action::Button(Button::Source)),
            "BT" | "PAIR" => out.push(Action::Button(Button::Bluetooth)),
            "POW:LONG" => out.push(Action::Shutdown),
            _ => match decimal(key) {
                Some(preset @ 1..=4) => {
                    out.extend([Action::Preset(preset as u8), Action::Tx(b"AXX+KEY+RDY\n")])
                }
                Some(_) => out.push(Action::Tx(b"AXX+KEY+NIL\n")),
                None => {}
            },
        }
    }

    fn hold_preset(preset: i32, out: &mut Vec<Action>) {
        const FAIL: [&[u8]; 10] = [
            b"AXX+PRE+FF0\n",
            b"AXX+PRE+FF1\n",
            b"AXX+PRE+FF2\n",
            b"AXX+PRE+FF3\n",
            b"AXX+PRE+FF4\n",
            b"AXX+PRE+FF5\n",
            b"AXX+PRE+FF6\n",
            b"AXX+PRE+FF7\n",
            b"AXX+PRE+FF8\n",
            b"AXX+PRE+FF9\n",
        ];
        out.push(Action::Activity);
        let Ok(preset) = usize::try_from(preset) else {
            return;
        };
        if (1..=4).contains(&preset) {
            out.push(Action::Button(Button::PresetHold(preset as u8)));
        }
        // Stock acknowledges a completed save, not receipt of the hold. We
        // only notify listeners and don't have a confirmed save to report.
        out.push(Action::Tx(FAIL[preset % 10]));
    }

    fn charge(&mut self, on: bool, out: &mut Vec<Action>) {
        self.charging = on;
        self.charging_known = true;
        out.extend([Action::Activity, Action::Charge(on)]);
    }

    fn battery_report(&mut self, measured: i32, out: &mut Vec<Action>) {
        let old = self.battery_pct;
        // A brief voltage rebound on battery is not a real increase in charge.
        let percent = if !self.charging && (1..=3).contains(&(measured - old)) {
            old
        } else {
            measured
        };
        let alert = if percent <= BAT_LOW && old > BAT_LOW {
            Some(BatteryAlert::Low)
        } else if percent > BAT_RECOVERED && old <= BAT_LOW {
            Some(BatteryAlert::Normal)
        } else {
            None
        };
        self.battery_pct = percent;
        out.push(Action::Battery { percent, alert });
    }
}

#[cfg(test)]
#[path = "panel_tests.rs"]
mod tests;
