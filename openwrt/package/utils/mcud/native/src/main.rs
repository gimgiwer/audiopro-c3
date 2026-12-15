#[cfg(any(test, feature = "openwrt"))]
mod battery;
mod config;
#[cfg(any(test, feature = "openwrt"))]
mod ma;
#[cfg(any(test, feature = "openwrt"))]
mod os;
#[cfg(any(test, feature = "openwrt"))]
mod panel;
#[cfg(any(test, feature = "openwrt"))]
mod power;

#[cfg(feature = "openwrt")]
mod daemon;
#[cfg(feature = "openwrt")]
#[path = "../../uart/src/frame.rs"]
mod frame;
#[cfg(feature = "openwrt")]
mod mixer;
#[cfg(feature = "openwrt")]
mod mqtt;
#[cfg(feature = "openwrt")]
mod source_lease;
#[cfg(feature = "openwrt")]
mod ubus;

fn main() -> std::process::ExitCode {
    let result = config::Config::parse(std::env::args_os().skip(1)).and_then(|cfg| {
        run(cfg
            .with_ma_panel_presets(std::env::var_os("MCUD_MA_PANEL_PRESETS").as_deref())
            .with_battery_telemetry(std::env::var_os("MCUD_BATTERY_TELEMETRY").as_deref()))
    });
    match result {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("mcud: {err}");
            std::process::ExitCode::FAILURE
        }
    }
}

#[cfg(feature = "openwrt")]
use daemon::run;

#[cfg(not(feature = "openwrt"))]
fn run(_: config::Config) -> std::io::Result<()> {
    Err(std::io::Error::other("rebuild with --features openwrt"))
}
