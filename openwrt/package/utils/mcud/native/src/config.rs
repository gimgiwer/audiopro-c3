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
        }
    }
}

impl Config {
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
}
