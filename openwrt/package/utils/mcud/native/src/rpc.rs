use super::*;
use crate::panel::rpc_preset_route;

impl Daemon {
    pub(super) fn rpc(
        &mut self,
        rpc: Rpc,
        args: &[Arg<'_>],
        reply: &mut Reply,
        now: Instant,
    ) -> libc::c_int {
        match (rpc, args) {
            (Rpc::Status, _) => {
                reply.bool(c"power", true);
                reply.bool(c"playing", self.playing);
                reply.bool(c"ma_connected", self.ma.connected());
                if let Some(standby) = self.panel.standby {
                    reply.bool(c"mcu_standby", standby);
                }
                reply.int(c"volume", self.visible_volume());
                reply.text(c"ma_status_feed", self.ma.status_feed());
                #[cfg(feature = "album-palette")]
                reply.text(c"ma_palette_feed", self.ma.palette_feed());
                reply.text(c"mcu_version", &self.panel.version);
                reply.text(c"source", self.panel.source.name());
                reply.int(c"battery", self.panel.battery_pct);
                reply.bool(c"charging", self.panel.charging);
                reply.bool(c"charging_known", self.panel.charging_known);
                reply.bool(c"mute", self.muted);
                self.power_policy(reply);
            }
            (Rpc::Volume, [Arg::Int(level)]) => {
                self.set_volume(*level, now);
                reply.int(c"volume", self.visible_volume());
            }
            (Rpc::Mute, [Arg::Int(mute)]) => {
                self.mute(*mute != 0, now);
                reply.bool(c"mute", self.muted);
            }
            (Rpc::Source, [Arg::Text(_)]) => return ubus::NOT_SUPPORTED,
            (Rpc::Network, [Arg::Text(state), link, error]) => self.network(state, *link, *error),
            (Rpc::PowerPolicy, [keepalive, auto, offline, timeout, aux, bt]) => {
                if let Arg::Int(k) = keepalive {
                    self.cfg.keepalive = (*k).max(0) as u32;
                }
                if let Arg::Int(a) = auto {
                    self.cfg.auto_sleep = (*a).max(0) as u32;
                }
                if let Arg::Int(n) = offline {
                    self.cfg.sleep_on_no_network = *n != 0;
                }
                if let Arg::Int(t) = timeout {
                    self.cfg.no_network_minutes = (*t).max(1) as u32;
                }
                if let Arg::Int(v) = aux {
                    self.cfg.sleep_in_aux = *v != 0;
                }
                if let Arg::Int(v) = bt {
                    self.cfg.sleep_in_bt = *v != 0;
                }
                self.power_policy(reply);
            }
            (Rpc::Preset, [Arg::Int(n)]) if (1..=4).contains(n) => {
                return self.rpc_preset(*n as u8, reply, now);
            }
            (Rpc::PowerOff, _) => self.poweroff = true,
            (Rpc::Transport, [Arg::Text(cmd)]) => return self.rpc_transport(cmd),
            _ => return ubus::INVALID,
        }
        ubus::OK
    }

    fn rpc_preset(&mut self, slot: u8, reply: &mut Reply, now: Instant) -> libc::c_int {
        let route = rpc_preset_route(
            slot,
            self.cfg.ma_panel_presets,
            self.cfg.ma_owns,
            self.cfg.standalone_preset_rpc,
            self.panel.confirmed_source(),
        );
        match route {
            PanelPresetRoute::MusicAssistant(command) => {
                if !self.submit_ma_preset(command, now) {
                    return ubus::NOT_FOUND;
                }
                reply.text(c"route", "music_assistant");
                reply.bool(c"submitted", true);
            }
            PanelPresetRoute::Legacy => {
                if !self.preset(slot, false) {
                    return ubus::NOT_FOUND;
                }
                self.button(&format!("preset_{slot}"), true);
                reply.text(c"route", "standalone");
                reply.bool(c"submitted", true);
            }
            PanelPresetRoute::Ignore => return ubus::NOT_SUPPORTED,
        }
        reply.int(c"preset", i32::from(slot));
        ubus::OK
    }

    fn power_policy(&self, reply: &mut Reply) {
        reply.int(c"keepalive_sec", self.cfg.keepalive as i32);
        reply.int(c"auto_sleep_min", self.cfg.auto_sleep as i32);
        reply.bool(c"sleep_on_no_network", self.cfg.sleep_on_no_network);
        reply.int(
            c"no_network_timeout_min",
            self.cfg.no_network_minutes as i32,
        );
        reply.bool(c"sleep_in_aux", self.cfg.sleep_in_aux);
        reply.bool(c"sleep_in_bt", self.cfg.sleep_in_bt);
        reply.text(
            c"power_mode",
            match (self.cfg.keepalive, self.cfg.auto_sleep) {
                (0, _) => "stock_19min_cutoff",
                (_, 0) => "always_on",
                _ => "custom_auto_sleep",
            },
        );
    }

    fn rpc_transport(&mut self, cmd: &str) -> libc::c_int {
        let sent = match cmd {
            "toggle" => self.transport(Transport::Toggle, false),
            "play" if !self.ma_transport() => self.transport(Transport::Play, false),
            "play" | "pause" | "stop" | "next" | "prev" => {
                if !self.ma_transport() {
                    return ubus::NOT_FOUND;
                }
                let sent = match cmd {
                    "play" => {
                        self.status.mode != Some(MaMode::Pause) || self.ma_send("button play")
                    }
                    "pause" => self.ma_send("button pause"),
                    "stop" => self.ma_send("stop"),
                    "next" => self.ma_send("button fwd"),
                    "prev" => self.ma_send("button rew"),
                    _ => false,
                };
                if sent {
                    self.ma_legacy_readback(false);
                }
                sent
            }
            _ => return ubus::INVALID,
        };
        if sent { ubus::OK } else { ubus::NOT_FOUND }
    }

    fn network(&mut self, state: &str, link: Arg<'_>, error: Arg<'_>) {
        match state.to_ascii_lowercase().as_str() {
            "connected" => {
                (self.net, self.sta, self.www, self.ra0) = (1, 1, 1, 0);
                self.tx(b"AXX+WPS+END\n");
                self.report("STA", 1);
                self.report("WWW", 1);
                self.report("RA0", 0);
            }
            "connecting" => {
                (self.net, self.sta) = (2, 2);
                self.report("STA", 2);
            }
            "ap" | "softap" => {
                (self.net, self.ra0) = (3, 0);
                self.report("RA0", 0);
            }
            "ap_link" => {
                self.ra0 = 1;
                self.report("RA0", 1);
            }
            "ap_unlink" => {
                self.ra0 = 2;
                self.report("RA0", 2);
            }
            "wps" => {
                self.net = 4;
                self.tx(b"AXX+WPS+001\n");
            }
            _ => {
                (self.net, self.sta, self.www) = (0, 0, 0);
                self.report("STA", 0);
                self.report("WWW", 0);
            }
        }
        if let Arg::Text(link) = link {
            self.eth = i32::from(link.eq_ignore_ascii_case("eth"));
            self.report("ETH", self.eth);
        }
        self.sensor("uplink", self.uplink());
        if let Arg::Text(err) = error {
            let code = match err.to_ascii_lowercase().as_str() {
                "connect_fail" | "timeout" => 3,
                "wrong_pwd" => 4,
                "unsupport" => 5,
                "miss_router" => 6,
                "dhcp_fail" => 7,
                _ => return,
            };
            self.sta = 0;
            self.report("STA", 0);
            self.report("STA", code);
        }
    }
}
