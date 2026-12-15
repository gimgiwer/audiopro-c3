use std::collections::VecDeque;
use std::io::{self, Read, Write};
use std::mem::size_of;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, SocketAddrV4, TcpStream, ToSocketAddrs};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::time::{Duration, Instant};

#[cfg(feature = "album-palette")]
use crate::palette;

const POLL_INTERVAL: Duration = Duration::from_secs(1);
const RETRY_MIN: Duration = Duration::from_secs(5);
const RETRY_MAX: Duration = Duration::from_secs(30);
const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
const RX_LIMIT: usize = 8192;
const TX_LIMIT: usize = 8192;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum MaMode {
    Stop,
    Play,
    Pause,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct MaStatus {
    pub mode: Option<MaMode>,
    pub power: Option<bool>,
    pub volume: Option<u8>,
    pub title: Option<String>,
    pub artist: Option<String>,
    pub album: Option<String>,
    pub artwork_url: Option<String>,
}

pub struct MaClient {
    host: String,
    port: u16,
    owns_volume: bool,
    stream: Option<TcpStream>,
    connecting: bool,
    connect_deadline: Instant,
    next_retry: Instant,
    retry: Duration,
    next_poll: Instant,
    resolving: Option<Receiver<io::Result<SocketAddrV4>>>,
    player: Option<String>,
    power: Option<bool>,
    rx: Vec<u8>,
    discard_line: bool,
    tx: VecDeque<u8>,
    #[cfg(feature = "album-palette")]
    palette: Option<palette::Client>,
    // A partial TCP line must finish before normal commands. No complete
    // palette frame ever occupies the ordinary control queue.
    #[cfg(feature = "album-palette")]
    palette_tail: Option<(palette::Line, usize)>,
}

impl MaClient {
    pub fn new(host: String, port: u16, owns_volume: bool) -> Self {
        let now = Instant::now();
        Self {
            host,
            port,
            owns_volume,
            stream: None,
            connecting: false,
            connect_deadline: now,
            next_retry: now,
            retry: RETRY_MIN,
            next_poll: now,
            resolving: None,
            player: None,
            power: None,
            rx: Vec::new(),
            discard_line: false,
            tx: VecDeque::new(),
            #[cfg(feature = "album-palette")]
            palette: None,
            #[cfg(feature = "album-palette")]
            palette_tail: None,
        }
    }

    pub fn fd(&self) -> Option<RawFd> {
        self.stream.as_ref().map(AsRawFd::as_raw_fd)
    }

    pub fn poll_events(&self) -> libc::c_short {
        libc::POLLIN
            | if self.connecting || !self.tx.is_empty() || self.has_palette_tail() {
                libc::POLLOUT
            } else {
                0
            }
    }

    fn has_palette_tail(&self) -> bool {
        #[cfg(feature = "album-palette")]
        return self.palette_tail.is_some();
        #[cfg(not(feature = "album-palette"))]
        false
    }

    #[cfg(feature = "album-palette")]
    pub(crate) fn set_palette(&mut self, client: palette::Client) {
        self.palette = Some(client);
    }

    #[cfg(feature = "album-palette")]
    pub(crate) fn revoke_palette(&mut self) {
        if let Some(client) = &mut self.palette {
            client.revoke();
        }
    }

    #[cfg(feature = "album-palette")]
    pub(crate) fn take_palette(&mut self) -> Option<palette::Packet> {
        self.palette.as_mut().and_then(palette::Client::take)
    }

    #[cfg(feature = "album-palette")]
    pub(crate) fn palette_tick(&mut self, eligible: bool, now: Instant) {
        let connected = eligible && self.connected();
        let available = self.tx.is_empty() && self.palette_tail.is_none();
        let player = if connected {
            self.player.as_deref()
        } else {
            None
        };
        if let Some(line) = self
            .palette
            .as_mut()
            .and_then(|client| client.tick(now, player, available))
        {
            self.send_palette(line);
        }
    }

    #[cfg(feature = "album-palette")]
    fn send_palette(&mut self, line: palette::Line) {
        if self.connected()
            && self.tx.is_empty()
            && self.palette_tail.is_none()
            && let Some(mut stream) = self.stream.as_ref()
            && let Ok(n) = stream.write(line.bytes())
            && n != 0
        {
            if n < line.bytes().len() {
                self.palette_tail = Some((line, n));
            }
            return;
        }
        // A blocked or failed cosmetic write never invokes the normal
        // transmit queue overflow/disconnect policy.
        if let Some(client) = &mut self.palette {
            client.failed_send();
        }
    }

    pub fn connected(&self) -> bool {
        self.stream.is_some() && !self.connecting
    }

    pub fn player_id(&self) -> Option<&str> {
        self.player.as_deref()
    }

    pub fn send(&mut self, command: &str) -> io::Result<()> {
        self.send_at(command, Instant::now())
    }

    fn send_at(&mut self, command: &str, now: Instant) -> io::Result<()> {
        let player = self
            .player_id()
            .ok_or(io::Error::from(io::ErrorKind::NotConnected))?;
        let size = player.len() + command.len() + 2;
        if size > 255 || command.bytes().any(|b| matches!(b, b'\r' | b'\n' | 0)) {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let line = format!("{player} {command}\n");
        self.write(line.as_bytes(), now)
    }

    pub fn tick(&mut self, now: Instant) -> io::Result<()> {
        if self.host.is_empty() {
            return Ok(());
        }
        if self.connecting && now >= self.connect_deadline {
            self.disconnect(now);
            return Err(io::ErrorKind::TimedOut.into());
        }
        if let Some(resolve) = &self.resolving {
            match resolve.try_recv() {
                Ok(address) => {
                    self.resolving = None;
                    return self.start(address, now);
                }
                Err(TryRecvError::Disconnected) => {
                    self.resolving = None;
                    return self.start(Err(io::Error::other("MA lookup stopped")), now);
                }
                Err(TryRecvError::Empty) => return Ok(()),
            }
        }
        if self.stream.is_none() && now >= self.next_retry {
            if let Ok(ip) = self.host.parse() {
                return self.start(Ok(SocketAddrV4::new(ip, self.port)), now);
            }
            // DNS may hang when Wi-Fi drops, so keep it off the watchdog/event thread.
            let (send, receive) = mpsc::sync_channel(1);
            let host = self.host.clone();
            let port = self.port;
            if let Err(e) = std::thread::Builder::new()
                .name("ma-dns".into())
                .spawn(move || {
                    let address =
                        (host.as_str(), port)
                            .to_socket_addrs()
                            .and_then(|mut addresses| {
                                addresses
                                    .find_map(|addr| match addr {
                                        SocketAddr::V4(v4) => Some(v4),
                                        SocketAddr::V6(_) => None,
                                    })
                                    .ok_or_else(|| {
                                        io::Error::new(
                                            io::ErrorKind::AddrNotAvailable,
                                            "MA host has no IPv4 address",
                                        )
                                    })
                            });
                    let _ = send.send(address);
                })
            {
                self.disconnect(now);
                return Err(e);
            }
            self.resolving = Some(receive);
        }
        if self.connected() && now >= self.next_poll {
            self.next_poll = now + POLL_INTERVAL;
            if self.player.is_none() {
                self.write(b"players 0 100\n", now)?;
            } else {
                self.send_at("status - 1 tags:alKd", now)?;
                if self.owns_volume && self.power != Some(true) {
                    self.send_at("mixer volume ?", now)?;
                }
            }
        }
        Ok(())
    }

    fn start(&mut self, address: io::Result<SocketAddrV4>, now: Instant) -> io::Result<()> {
        match address.and_then(connect) {
            Ok((stream, pending)) => {
                self.stream = Some(stream);
                self.connecting = pending;
                self.connect_deadline = now + CONNECT_TIMEOUT;
                if !pending {
                    self.retry = RETRY_MIN;
                    self.next_poll = now;
                }
                Ok(())
            }
            Err(error) => {
                self.disconnect(now);
                Err(error)
            }
        }
    }

    pub fn ready(&mut self, events: libc::c_short, now: Instant) -> io::Result<Vec<MaStatus>> {
        let result = self.on_ready(events, now);
        if result.is_err() && self.stream.is_some() {
            self.disconnect(now);
        }
        result
    }

    fn on_ready(&mut self, events: libc::c_short, now: Instant) -> io::Result<Vec<MaStatus>> {
        let Some(stream) = self.stream.as_ref() else {
            return Ok(Vec::new());
        };
        if events == 0 {
            return Ok(Vec::new());
        }
        if self.connecting {
            if let Some(error) = stream.take_error()? {
                return Err(error);
            }
            self.connecting = false;
            self.retry = RETRY_MIN;
            self.next_poll = now;
        }
        if events & libc::POLLOUT != 0 {
            self.flush()?;
        }
        let mut statuses = Vec::new();
        if events & libc::POLLIN != 0 {
            let stream = self.stream.as_ref().ok_or(io::ErrorKind::NotConnected)?;
            let local = stream.local_addr()?.ip();
            let mut buffer = [0; 2048];
            let n = loop {
                match (&*stream).read(&mut buffer) {
                    Ok(0) => return Err(io::ErrorKind::UnexpectedEof.into()),
                    Ok(n) => break n,
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                    Err(e) if e.kind() == io::ErrorKind::WouldBlock => break 0,
                    Err(e) => return Err(e),
                }
            };
            for &byte in &buffer[..n] {
                if byte == b'\n' {
                    if !self.discard_line && !self.rx.is_empty() {
                        let line = std::mem::take(&mut self.rx);
                        #[cfg(feature = "album-palette")]
                        if palette::Client::is_reply(&line) {
                            if let Some(reply) =
                                self.palette.as_mut().and_then(|p| p.receive(now, &line))
                            {
                                self.send_palette(reply);
                            }
                            self.rx = line;
                            self.rx.clear();
                            self.discard_line = false;
                            continue;
                        }
                        if let Some(status) = self.parse(&line, local) {
                            statuses.push(status);
                        }
                        self.rx = line;
                    }
                    self.rx.clear();
                    self.discard_line = false;
                } else if self.rx.len() == RX_LIMIT {
                    self.discard_line = true;
                } else if !self.discard_line {
                    self.rx.push(byte);
                }
            }
        }
        if events & (libc::POLLERR | libc::POLLHUP | libc::POLLNVAL) != 0 {
            return Err(io::ErrorKind::BrokenPipe.into());
        }
        Ok(statuses)
    }

    fn disconnect(&mut self, now: Instant) {
        self.stream = None;
        self.connecting = false;
        self.player = None;
        self.power = None;
        self.rx.clear();
        self.discard_line = false;
        self.tx.clear();
        #[cfg(feature = "album-palette")]
        {
            self.palette_tail = None;
            self.revoke_palette();
        }
        self.next_retry = now + self.retry;
        self.retry = (self.retry * 2).min(RETRY_MAX);
    }

    fn write(&mut self, data: &[u8], now: Instant) -> io::Result<()> {
        if !self.connected() {
            return Err(io::ErrorKind::NotConnected.into());
        }
        if data.len() > TX_LIMIT - self.tx.len() {
            self.disconnect(now);
            return Err(io::Error::other("MA CLI transmit queue full"));
        }
        self.tx.extend(data);
        let result = self.flush();
        if result.is_err() {
            self.disconnect(now);
        }
        result
    }

    fn flush(&mut self) -> io::Result<()> {
        let mut stream = self.stream.as_ref().ok_or(io::ErrorKind::NotConnected)?;
        #[cfg(feature = "album-palette")]
        while let Some((line, offset)) = &mut self.palette_tail {
            match stream.write(&line.bytes()[*offset..]) {
                Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
                Ok(n) => {
                    *offset += n;
                    if *offset == line.bytes().len() {
                        self.palette_tail = None;
                    }
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => return Ok(()),
                Err(e) => return Err(e),
            }
        }
        while !self.tx.is_empty() {
            let (chunk, _) = self.tx.as_slices();
            match stream.write(chunk) {
                Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
                Ok(n) => {
                    self.tx.drain(..n);
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
                Err(e) => return Err(e),
            }
        }
        Ok(())
    }

    fn parse(&mut self, line: &[u8], local: IpAddr) -> Option<MaStatus> {
        if self.player.is_none() {
            if !line.starts_with(b"players ") {
                return None;
            }
            self.player = discover_player(line, local);
            return None;
        }
        let status = parse_status(line, self.player_id()?);
        if let Some(power) = status.power {
            self.power = Some(power);
        }
        (status != MaStatus::default()).then_some(status)
    }
}

fn connect(addr: SocketAddrV4) -> io::Result<(TcpStream, bool)> {
    // SAFETY: socket flags and family describe a TCP/IPv4 socket.
    let fd = unsafe {
        libc::socket(
            libc::AF_INET,
            libc::SOCK_STREAM | libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC,
            0,
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: socket returned a new descriptor; its ownership stays unique.
    let fd = unsafe { OwnedFd::from_raw_fd(fd) };
    let address = libc::sockaddr_in {
        sin_family: libc::AF_INET as libc::sa_family_t,
        sin_port: addr.port().to_be(),
        sin_addr: libc::in_addr {
            s_addr: u32::from_ne_bytes(addr.ip().octets()),
        },
        sin_zero: [0; 8],
    };
    // SAFETY: pointer and length cover the initialized IPv4 sockaddr, and fd is open.
    let result = unsafe {
        libc::connect(
            fd.as_raw_fd(),
            (&raw const address).cast(),
            size_of::<libc::sockaddr_in>() as libc::socklen_t,
        )
    };
    if result == 0 {
        return Ok((fd.into(), false));
    }
    let error = io::Error::last_os_error();
    if error.raw_os_error() != Some(libc::EINPROGRESS) {
        return Err(error);
    }
    Ok((fd.into(), true))
}

fn tokens(line: &[u8]) -> impl Iterator<Item = String> + '_ {
    line.split(|b| b.is_ascii_whitespace())
        .filter(|token| !token.is_empty())
        .map(url_decode)
}

fn url_decode(token: &[u8]) -> String {
    let mut decoded = Vec::with_capacity(token.len());
    let mut i = 0;
    while i < token.len() {
        if token[i] == b'%'
            && i + 2 < token.len()
            && let (Some(high), Some(low)) = (
                (token[i + 1] as char).to_digit(16),
                (token[i + 2] as char).to_digit(16),
            )
        {
            decoded.push((high * 16 + low) as u8);
            i += 3;
        } else {
            decoded.push(token[i]);
            i += 1;
        }
    }
    String::from_utf8_lossy(&decoded).into_owned()
}

fn discover_player(line: &[u8], local: IpAddr) -> Option<String> {
    let mut pending = None;
    for token in tokens(line) {
        if let Some((key, value)) = token.split_once(':') {
            match key {
                "playerid" => {
                    pending = (!value.is_empty()
                        && value.len() < 64
                        && value
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b":_-".contains(&b)))
                    .then(|| value.to_owned());
                }
                "ip" => {
                    let host = value
                        .split(':')
                        .next()
                        .and_then(|ip| ip.parse::<Ipv4Addr>().ok());
                    if host.map(IpAddr::V4) == Some(local) && pending.is_some() {
                        return pending;
                    }
                }
                _ => {}
            }
        }
    }
    None
}

fn parse_status(line: &[u8], id: &str) -> MaStatus {
    let mut fields = tokens(line);
    if fields.next().as_deref() != Some(id) {
        return MaStatus::default();
    }
    let mut status = MaStatus::default();
    let mut current_index = None;
    let mut index = None;
    while let Some(field) = fields.next() {
        if field == "mixer" && fields.next().as_deref() == Some("volume") {
            if let Some(value) = fields.next() {
                let value = if value == "?" {
                    fields.next()
                } else {
                    Some(value)
                };
                status.volume = value.and_then(|number| parse_volume(&number));
            }
        } else if let Some((key, value)) = field.split_once(':') {
            match key {
                "mixer volume" => status.volume = parse_volume(value),
                "mode" => {
                    status.mode = Some(match value {
                        "play" => MaMode::Play,
                        "pause" => MaMode::Pause,
                        _ => MaMode::Stop,
                    });
                }
                "power" => status.power = value.parse::<u8>().ok().map(|n| n != 0),
                "playlist_cur_index" => current_index = value.parse::<i32>().ok(),
                "playlist index" => index = value.parse::<i32>().ok(),
                "current_title" if status.title.is_none() => status.title = bounded(value, 127),
                "title" if index.is_some() && index == current_index => {
                    status.title = bounded(value, 127);
                }
                "artist" if index.is_some() && index == current_index => {
                    status.artist = bounded(value, 127);
                }
                "album" if index.is_some() && index == current_index => {
                    status.album = bounded(value, 127);
                }
                "artwork_url" if index.is_some() && index == current_index => {
                    status.artwork_url = bounded(value, 255);
                }
                _ => {}
            }
        }
    }
    status
}

fn parse_volume(value: &str) -> Option<u8> {
    let n: i16 = value.parse().ok()?;
    (n >= 0).then_some(n.min(100) as u8)
}

fn bounded(value: &str, bytes: usize) -> Option<String> {
    let length = value.floor_char_boundary(value.len().min(bytes));
    let cleaned: String = value[..length]
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();
    (!cleaned.is_empty()).then_some(cleaned)
}

#[cfg(test)]
mod tests {
    #[cfg(feature = "album-palette")]
    #[test]
    fn partial_cosmetic_line_finishes_before_ordinary_control() {
        use std::net::{TcpListener, TcpStream};
        let now = Instant::now();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let stream = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (mut peer, _) = listener.accept().unwrap();
        peer.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
        stream.set_nonblocking(true).unwrap();
        let mut client = MaClient::new(String::new(), 9090, true);
        client.stream = Some(stream);
        client.player = Some("02:00:00:00:00:42".into());
        let mut palette = crate::palette::fixture(now);
        let line = palette.tick(now, Some("02:00:00:00:00:42"), true).unwrap();
        // Simulate the short first write; only that already committed line
        // has a continuation. Ordinary commands do not concatenate to it.
        let end = 7;
        client
            .stream
            .as_mut()
            .unwrap()
            .write_all(&line.bytes()[..end])
            .unwrap();
        client.palette_tail = Some((line, end));
        client.send_at("button pause", now).unwrap();
        let expected = [line.bytes(), b"02:00:00:00:00:42 button pause\n"].concat();
        let mut out = vec![0; expected.len()];
        peer.read_exact(&mut out).unwrap();
        assert_eq!(out, expected);
        assert!(client.palette_tail.is_none());
        assert!(client.connected());
    }

    #[cfg(feature = "album-palette")]
    #[test]
    fn cosmetic_poll_does_not_consume_or_abort_full_normal_queue() {
        use std::net::{TcpListener, TcpStream};
        let now = Instant::now();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let stream = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (mut peer, _) = listener.accept().unwrap();
        peer.set_nonblocking(true).unwrap();
        stream.set_nonblocking(true).unwrap();
        let mut client = MaClient::new(String::new(), 9090, true);
        client.stream = Some(stream);
        client.player = Some("02:00:00:00:00:42".into());
        client.set_palette(crate::palette::fixture(now));
        client.tx.resize(TX_LIMIT, b'n');
        client.palette_tick(true, now);
        assert!(client.connected());
        assert_eq!(client.tx.len(), TX_LIMIT);
        assert!(client.tx.iter().all(|&b| b == b'n'));
        assert!(client.palette_tail.is_none());
        let mut buf = [0; 128];
        assert_eq!(
            peer.read(&mut buf).unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
        assert!(client.take_palette().is_none());
    }

    use super::*;
    use std::io::{BufRead, BufReader};
    use std::net::TcpListener;

    #[test]
    fn cli_selects_local_player_and_ignores_next_track_metadata() {
        let local = "10.0.100.3".parse().unwrap();
        let reply = b"players 0 100 count%3A2 playerid%3Aaaa ip%3A10.0.100.9%3A20 playerid%3A02%3A22%3A6c%3Ab8%3A85%3Aac ip%3A10.0.100.3%3A20";
        let id = discover_player(reply, local).unwrap();
        assert_eq!(id, "02:22:6c:b8:85:ac");
        let line = b"02%3A22%3A6c%3Ab8%3A85%3Aac status - 1 mode%3Aplay power%3A1 mixer%20volume%3A55 playlist_cur_index%3A5 playlist%20index%3A5 title%3AMy%20Song artist%3AArtist playlist%20index%3A6 title%3ANext";
        let status = parse_status(line, &id);
        assert_eq!(status.mode, Some(MaMode::Play));
        assert_eq!(status.power, Some(true));
        assert_eq!(status.volume, Some(55));
        assert_eq!(status.title.as_deref(), Some("My Song"));
        assert_eq!(status.artist.as_deref(), Some("Artist"));
        assert_eq!(
            parse_status(b"wrong mixer volume ? 55", &id),
            MaStatus::default()
        );
        assert_eq!(
            parse_status(format!("{id} mixer volume ? 35").as_bytes(), &id).volume,
            Some(35)
        );
    }

    #[test]
    fn loopback_stream_polls_routes_and_retries() {
        let server = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = MaClient::new(
            "127.0.0.1".into(),
            server.local_addr().unwrap().port(),
            false,
        );
        let now = Instant::now();
        client.tick(now).unwrap();
        server.set_nonblocking(true).unwrap();
        let accept_deadline = Instant::now() + Duration::from_secs(1);
        let (mut peer, _) = loop {
            match server.accept() {
                Ok(peer) => break peer,
                Err(e)
                    if e.kind() == io::ErrorKind::WouldBlock
                        && Instant::now() < accept_deadline =>
                {
                    std::thread::sleep(Duration::from_millis(1))
                }
                Err(e) => panic!("loopback accept: {e}"),
            }
        };
        peer.set_nodelay(true).unwrap();
        peer.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
        let mut incoming = BufReader::new(peer.try_clone().unwrap());
        if !client.connected() {
            client.ready(libc::POLLOUT, now).unwrap();
        }
        client.tick(now).unwrap();
        let mut cmd = String::new();
        incoming.read_line(&mut cmd).unwrap();
        assert_eq!(cmd, "players 0 100\n");
        peer.write_all(b"players 0 100 playerid%3Aplayer ip%3A127.0.0.1%3A42\n")
            .unwrap();
        client.ready(libc::POLLIN, now).unwrap();
        assert_eq!(client.player_id(), Some("player"));
        client.send("button play_pause").unwrap();
        cmd.clear();
        incoming.read_line(&mut cmd).unwrap();
        assert_eq!(cmd, "player button play_pause\n");
        assert_eq!(
            client.send("button pause\npower 0").unwrap_err().kind(),
            io::ErrorKind::InvalidInput
        );
        client.tick(now + POLL_INTERVAL).unwrap();
        cmd.clear();
        incoming.read_line(&mut cmd).unwrap();
        assert_eq!(cmd, "player status - 1 tags:alKd\n");
        peer.write_all(b"player status - 1 mode%3A").unwrap();
        assert!(client.ready(libc::POLLIN, now).unwrap().is_empty());
        peer.write_all(b"pause mixer%20volume%3A42\n").unwrap();
        let deadline = Instant::now() + Duration::from_secs(1);
        let statuses = loop {
            let statuses = client.ready(libc::POLLIN, now).unwrap();
            if !statuses.is_empty() || Instant::now() >= deadline {
                break statuses;
            }
            std::thread::sleep(Duration::from_millis(1));
        };
        assert_eq!(statuses.len(), 1);
        assert_eq!(statuses[0].mode, Some(MaMode::Pause));
        assert_eq!(statuses[0].volume, Some(42));
        drop(incoming);
        drop(peer);
        assert!(client.ready(libc::POLLHUP, now).is_err());
        assert!(!client.connected());
        assert!(client.player_id().is_none());
        client
            .tick(now + RETRY_MIN - Duration::from_millis(1))
            .unwrap();
        assert!(client.fd().is_none());
        client.tick(now + RETRY_MIN).unwrap();
        assert!(client.fd().is_some());
    }
}
