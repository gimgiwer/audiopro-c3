mod config;
#[cfg(any(test, feature = "openwrt"))]
mod ma;
#[cfg(any(test, feature = "openwrt"))]
mod os;
#[cfg(all(feature = "album-palette", any(test, feature = "openwrt")))]
mod palette;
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
    let result = config::Config::parse(std::env::args_os().skip(1)).and_then(|mut cfg| {
        cfg.shared_spotify_volume = !cfg.ma_owns
            && std::env::var_os("MCUD_C3_SPOTIFY_VOLUME").is_some_and(|value| value == "1");
        run(cfg
            .with_ma_event_status(std::env::var_os("MCUD_MA_EVENT_STATUS").as_deref())
            .with_ma_palette_push(std::env::var_os("MCUD_MA_PALETTE_PUSH").as_deref())
            .with_ma_panel_presets(std::env::var_os("MCUD_MA_PANEL_PRESETS").as_deref())
            .with_standalone_preset_rpc(std::env::var_os("MCUD_STANDALONE_PRESET_RPC").as_deref()))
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
