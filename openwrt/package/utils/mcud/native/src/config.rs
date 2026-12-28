use std::ffi::OsString;
use std::io;

pub(crate) struct Config {
    pub volume: i32,
    pub log: i32,
    pub keepalive: u32,
    pub auto_sleep: u32,
    pub sleep_in_aux: bool,
    pub sleep_in_bt: bool,
    pub sleep_on_no_network: bool,
    pub no_network_minutes: u32,
    pub mqtt: bool,
    pub mqtt_host: String,
    pub mqtt_port: u16,
    pub mqtt_user: String,
    pub mqtt_password: String,
    pub prefix: String,
    pub ma_host: String,
    pub ma_port: u16,
    pub ma_step: i32,
    pub ma_owns: bool,
    pub ma_event_status: bool,
    pub ma_palette_push: bool,
    pub ma_panel_presets: u8,
    pub standalone_preset_rpc: bool,
    pub shared_spotify_volume: bool,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            volume: 25,
            log: 2,
            keepalive: 60,
            auto_sleep: 0,
            sleep_in_aux: false,
            sleep_in_bt: false,
            sleep_on_no_network: false,
            no_network_minutes: 10,
            mqtt: true,
            mqtt_host: String::new(),
            mqtt_port: 1883,
            mqtt_user: String::new(),
            mqtt_password: String::new(),
            prefix: "audiopro_c3".into(),
            ma_host: String::new(),
            ma_port: 9090,
            ma_step: 5,
            ma_owns: false,
            ma_event_status: false,
            ma_palette_push: false,
            ma_panel_presets: 0,
            standalone_preset_rpc: false,
            shared_spotify_volume: false,
        }
    }
}

impl Config {
    pub fn with_ma_event_status(mut self, setting: Option<&std::ffi::OsStr>) -> Self {
        self.ma_event_status = self.ma_owns && setting.is_some_and(|s| s == "1");
        self
    }

    pub fn with_ma_palette_push(mut self, setting: Option<&std::ffi::OsStr>) -> Self {
        self.ma_palette_push = setting.is_some_and(|s| s == "1");
        self
    }

    pub fn with_ma_panel_presets(mut self, setting: Option<&std::ffi::OsStr>) -> Self {
        if let Some(value) = setting {
            self.ma_panel_presets = value.to_str().and_then(preset_mask).unwrap_or_else(|| {
                eprintln!(
                    "mcud: invalid MA panel presets; expected slots 1..4 separated by commas"
                );
                0
            });
        }
        self
    }

    pub fn with_standalone_preset_rpc(mut self, setting: Option<&std::ffi::OsStr>) -> Self {
        self.standalone_preset_rpc = !self.ma_owns && setting.is_some_and(|s| s == "1");
        self
    }

    pub fn parse(args: impl IntoIterator<Item = OsString>) -> io::Result<Self> {
        let mut args = args.into_iter();
        let mut config = Self::default();
        while let Some(arg) = args.next() {
            let option = arg
                .into_string()
                .map_err(|_| invalid("option is not UTF-8"))?;
            let mut value = || {
                args.next()
                    .and_then(|arg| arg.into_string().ok())
                    .ok_or_else(|| invalid(format!("missing or invalid argument for {option}")))
            };
            let mut number = || {
                value()?
                    .parse::<i32>()
                    .map_err(|_| invalid(format!("expected a number for {option}")))
            };
            match option.as_str() {
                "-a" => config.sleep_in_aux = true,
                "-b" => config.sleep_in_bt = true,
                "-n" => config.sleep_on_no_network = true,
                "-m" => config.mqtt = false,
                "-o" => config.ma_owns = true,
                "-l" => config.log = number()?.clamp(0, 3),
                "-v" => config.volume = number()?.clamp(0, 100),
                "-k" => config.keepalive = number()?.max(0) as u32,
                "-s" => config.auto_sleep = number()?.max(0) as u32,
                "-N" => config.no_network_minutes = number()?.max(1) as u32,
                "-G" => config.ma_step = number()?.clamp(1, 25),
                "-p" => config.mqtt_port = port(number()?, 1883)?,
                "-Q" => config.ma_port = port(number()?, 9090)?,
                "-h" => config.mqtt_host = value()?,
                "-u" => config.mqtt_user = value()?,
                "-P" => config.mqtt_password = value()?,
                "-t" => config.prefix = value()?,
                "-A" => config.ma_host = value()?,
                _ => return Err(invalid("unknown option")),
            }
        }
        if config.ma_host.is_empty() {
            config.ma_host.clone_from(&config.mqtt_host);
        }
        config.mqtt &= !config.mqtt_host.is_empty();
        Ok(config)
    }
}

fn preset_mask(value: &str) -> Option<u8> {
    if value.is_empty() {
        return Some(0);
    }
    value.split(',').try_fold(0, |mask, slot| {
        let [n @ b'1'..=b'4'] = slot.as_bytes() else {
            return None;
        };
        Some(mask | 1 << (n - b'1'))
    })
}

fn invalid(message: impl Into<String>) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message.into())
}

fn port(value: i32, fallback: u16) -> io::Result<u16> {
    if value <= 0 {
        return Ok(fallback);
    }
    value.try_into().map_err(|_| invalid("port out of range"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn panel_preset_slots_are_opt_in_and_checked_as_one_setting() {
        use std::ffi::OsStr;
        assert_eq!(Config::default().ma_panel_presets, 0);
        let mask = |value| {
            Config::default()
                .with_ma_panel_presets(Some(OsStr::new(value)))
                .ma_panel_presets
        };
        assert_eq!(mask(""), 0);
        assert_eq!(mask("2,4,2"), 0b1010);
        assert_eq!(mask("1,2,3,4"), 0b1111);
        for invalid in ["0", "05", "1,", "1, 2", "1,5", "1,button play"] {
            assert_eq!(mask(invalid), 0);
        }
    }

    #[test]
    fn standalone_preset_rpc_requires_an_explicit_profile_flag() {
        use std::ffi::OsStr;
        let opt_in = Some(OsStr::new("1"));
        assert!(!Config::default().standalone_preset_rpc);
        assert!(
            Config::default()
                .with_standalone_preset_rpc(opt_in)
                .standalone_preset_rpc
        );
        assert!(
            !Config::default()
                .with_standalone_preset_rpc(Some(OsStr::new("true")))
                .standalone_preset_rpc
        );
        let owns = Config {
            ma_owns: true,
            ..Config::default()
        };
        assert!(
            !owns
                .with_standalone_preset_rpc(opt_in)
                .standalone_preset_rpc
        );
    }

    #[test]
    fn procd_flags() {
        let config = Config::parse(
            "-m -h example -P pass -v -5 -k -1 -Q 0 -A ma.test -G 50 -o -n -N 7"
                .split_whitespace()
                .map(OsString::from),
        )
        .unwrap();
        assert_eq!(config.ma_host, "ma.test");
        assert_eq!(config.mqtt_password, "pass");
        assert_eq!(config.ma_port, 9090);
        assert_eq!(config.ma_step, 25);
        assert_eq!(config.volume, 0);
        assert_eq!(config.keepalive, 0);
        assert_eq!(config.no_network_minutes, 7);
        assert!(config.ma_owns && config.sleep_on_no_network);
        assert!(!config.mqtt);
    }
    #[test]
    fn event_status_requires_an_explicit_ma_owned_profile_opt_in() {
        let on = Some(std::ffi::OsStr::new("1"));
        assert!(!Config::default().with_ma_event_status(on).ma_event_status);
        let owns = Config {
            ma_owns: true,
            ..Config::default()
        };
        assert!(!owns.ma_event_status);
        assert!(owns.with_ma_event_status(on).ma_event_status);
    }
}
