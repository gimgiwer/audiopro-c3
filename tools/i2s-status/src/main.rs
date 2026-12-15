use std::fs::File;
use std::io::{self, Read, Write};
use std::process::ExitCode;

const LIMIT: usize = 2048;
const STATUS: &str = "/proc/asound/card0/pcm0p/sub0/status";
const HW_PARAMS: &str = "/proc/asound/card0/pcm0p/sub0/hw_params";

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn field<'a>(input: &'a str, name: &str) -> Option<&'a str> {
    input.lines().find_map(|line| {
        let (key, value) = line.split_once(':')?;
        (key.trim_end() == name).then(|| value.trim())
    })
}

fn token<'a>(input: &'a str, name: &str) -> io::Result<&'a str> {
    field(input, name)
        .filter(|s| {
            !s.is_empty()
                && s.bytes()
                    .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit() || b == b'_')
        })
        .ok_or_else(|| invalid("invalid ALSA format or access"))
}

fn number(input: &str, name: &str) -> io::Result<u32> {
    field(input, name)
        .and_then(|value| {
            let value = if name == "rate" {
                value.split_ascii_whitespace().next()?
            } else {
                value
            };
            value.parse::<u32>().ok()
        })
        .filter(|&value| value != 0)
        .ok_or_else(|| invalid("invalid ALSA rate, channels, period or buffer size"))
}

fn state(status: &str) -> io::Result<&str> {
    if status.trim() == "closed" {
        return Ok("CLOSED");
    }
    match field(status, "state") {
        Some(
            s @ ("OPEN" | "SETUP" | "PREPARED" | "RUNNING" | "XRUN" | "DRAINING" | "PAUSED"
            | "SUSPENDED" | "DISCONNECTED"),
        ) => Ok(s),
        _ => Err(invalid("invalid ALSA playback state")),
    }
}

fn snapshot(status: &str, params: &str) -> io::Result<String> {
    let state = state(status)?;
    if state == "CLOSED" {
        return Ok("state: CLOSED\n".into());
    }
    if matches!(params.trim(), "closed" | "no setup") {
        // ALSA may close or reconfigure the stream between procfs reads.
        return Ok(format!("state: {state}\nhw_params: {}\n", params.trim()));
    }
    let format = token(params, "format")?;
    let access = token(params, "access")?;
    let channels = number(params, "channels")?;
    let rate = number(params, "rate")?;
    let period = number(params, "period_size")?;
    let buffer = number(params, "buffer_size")?;
    if period > buffer {
        return Err(invalid("ALSA period exceeds buffer"));
    }
    Ok(format!(
        "state: {state}\nformat: {format}\naccess: {access}\nchannels: {channels}\n\
         rate: {rate} Hz\nperiod: {period} frames\nbuffer: {buffer} frames\n"
    ))
}

fn read_bounded(file: impl Read) -> io::Result<String> {
    let mut text = String::new();
    file.take((LIMIT + 1) as u64).read_to_string(&mut text)?;
    if text.len() > LIMIT {
        return Err(invalid("ALSA procfs file exceeds read limit"));
    }
    Ok(text)
}

fn read_proc(path: &str) -> io::Result<String> {
    File::open(path)
        .and_then(read_bounded)
        .map_err(|error| io::Error::new(error.kind(), format!("{path}: {error}")))
}

fn run() -> io::Result<()> {
    let status = read_proc(STATUS)?;
    let params = if state(&status)? == "CLOSED" {
        String::new()
    } else {
        read_proc(HW_PARAMS)?
    };
    io::stdout()
        .lock()
        .write_all(snapshot(&status, &params)?.as_bytes())
}

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    if let Some(arg) = args.next() {
        if arg == "--help" && args.next().is_none() {
            println!(
                "Usage: i2s-status\nRead the Audio Pro C3 ALSA playback state and PCM parameters."
            );
            return ExitCode::SUCCESS;
        }
        eprintln!("Usage: i2s-status");
        return ExitCode::from(2);
    }
    if let Err(error) = run() {
        eprintln!("i2s-status: {error}");
        ExitCode::FAILURE
    } else {
        ExitCode::SUCCESS
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const STATUS: &str = concat!(
        "state: RUNNING\nowner_pid   : 431\n",
        "trigger_time: 41.550000000\ndelay: 25\nhw_ptr     : 3156\n",
    );
    const PARAMS: &str = concat!(
        "access: MMAP_INTERLEAVED\nformat: S24_LE\nsubformat: STD\n",
        "channels: 2\nrate: 44100 (44100/1)\nperiod_size: 1024\nbuffer_size: 6144\n",
    );

    #[test]
    fn reports_only_audio_configuration_and_state() {
        assert_eq!(
            snapshot(STATUS, PARAMS).unwrap(),
            concat!(
                "state: RUNNING\nformat: S24_LE\naccess: MMAP_INTERLEAVED\n",
                "channels: 2\nrate: 44100 Hz\nperiod: 1024 frames\nbuffer: 6144 frames\n",
            )
        );
    }

    #[test]
    fn distinguishes_closed_and_unconfigured_streams() {
        assert_eq!(snapshot("closed\n", PARAMS).unwrap(), "state: CLOSED\n");
        assert_eq!(
            snapshot("state: OPEN\n", "no setup\n").unwrap(),
            "state: OPEN\nhw_params: no setup\n"
        );
        assert_eq!(
            snapshot(STATUS, "closed\n").unwrap(),
            "state: RUNNING\nhw_params: closed\n"
        );
    }

    #[test]
    fn rejects_invalid_state_and_configuration() {
        for (status, params) in [
            ("error -1\n", PARAMS.to_owned()),
            ("state: garbage\n", PARAMS.to_owned()),
            (STATUS, PARAMS.replace("44100 (44100/1)", "0 (0/1)")),
            (STATUS, PARAMS.replace("6144", "256")),
            (
                STATUS,
                PARAMS.replace("format: S24_LE", "format: S24_LE invalid"),
            ),
            (STATUS, PARAMS.replace("channels: 2\n", "")),
        ] {
            assert_eq!(
                snapshot(status, &params).unwrap_err().kind(),
                io::ErrorKind::InvalidData
            );
        }
    }

    #[test]
    fn rejects_oversized_and_non_utf8_input() {
        assert_eq!(read_bounded(&[b'a'; LIMIT][..]).unwrap().len(), LIMIT);
        assert_eq!(
            read_bounded(&[b'a'; LIMIT + 1][..]).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        assert_eq!(
            read_bounded(&[0xff][..]).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }
}
