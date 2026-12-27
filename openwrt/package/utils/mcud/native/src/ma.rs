use std::collections::VecDeque;
use std::io::{self, Read, Write};
use std::mem::size_of;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, SocketAddrV4, TcpStream, ToSocketAddrs};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::time::{Duration, Instant};

#[cfg(feature = "album-palette")]
use crate::palette;

const LEGACY_POLL_INTERVAL: Duration = Duration::from_secs(1);
const DISCOVERY_INTERVAL: Duration = Duration::from_secs(3);
const DISCOVERY_TRIES: u8 = 3;
const SUBSCRIPTION_TIMEOUT: Duration = Duration::from_secs(5);
const STATUS_QUERY: &str = "status - 1 tags:alKd";

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Subscription {
    Discover {
        tries: u8,
        at: Instant,
    },
    Subscribe,
    Ack {
        until: Instant,
    },
    Initial {
        until: Instant,
    },
    Live {
        seq: u32,
        resync_until: Option<Instant>,
    },
}

impl Subscription {
    fn new(now: Instant) -> Self {
        Self::Discover { tries: 0, at: now }
    }
}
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
    pub snapshot: bool,
    pub mode: Option<MaMode>,
    pub power: Option<bool>,
    pub volume: Option<u8>,
    pub title: Option<String>,
    pub artist: Option<String>,
    pub album: Option<String>,
    pub artwork_url: Option<String>,
}

#[cfg(feature = "album-palette")]
enum PaletteFeed {
    Legacy(palette::Client),
    Push(palette::PushClient),
}

#[cfg(feature = "album-palette")]
impl PaletteFeed {
    fn suspend_source(&mut self) {
        match self {
            Self::Legacy(client) => client.revoke(),
            Self::Push(client) => client.suspend_source(),
        }
    }

    fn disconnected(&mut self) {
        match self {
            Self::Legacy(client) => client.revoke(),
            Self::Push(client) => client.disconnected(),
        }
    }

    fn take(&mut self) -> Option<palette::Packet> {
        match self {
            Self::Legacy(client) => client.take(),
            Self::Push(client) => client.take(),
        }
    }

    fn failed_send(&mut self) {
        match self {
            Self::Legacy(client) => client.failed_send(),
            Self::Push(client) => client.failed_send(),
        }
    }

    fn receive(&mut self, now: Instant, line: &[u8]) -> Option<palette::Line> {
        match self {
            Self::Legacy(client) => client.receive(now, line),
            Self::Push(client) => client.receive(now, line),
        }
    }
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
    subscription: Option<Subscription>,
    resolving: Option<Receiver<io::Result<SocketAddrV4>>>,
    player: Option<String>,
    power: Option<bool>,
    rx: Vec<u8>,
    discard_line: bool,
    tx: VecDeque<u8>,
    #[cfg(feature = "album-palette")]
    palette: Option<PaletteFeed>,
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
            subscription: None,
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

    pub fn with_event_status(mut self, enabled: bool) -> Self {
        self.subscription = enabled.then(|| Subscription::new(Instant::now()));
        self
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
        self.palette = Some(PaletteFeed::Legacy(client));
    }

    #[cfg(feature = "album-palette")]
    pub(crate) fn set_palette_push(&mut self, client: palette::PushClient) {
        self.palette = Some(PaletteFeed::Push(client));
    }

    #[cfg(feature = "album-palette")]
    pub(crate) fn revoke_palette(&mut self) {
        if let Some(client) = &mut self.palette {
            client.suspend_source();
        }
    }

    #[cfg(feature = "album-palette")]
    pub(crate) fn palette_feed(&self) -> &'static str {
        match &self.palette {
            None => "off",
            Some(PaletteFeed::Legacy(_)) => "legacy",
            Some(PaletteFeed::Push(client)) if client.subscribed() => "push",
            Some(PaletteFeed::Push(_)) => "waiting",
        }
    }

    #[cfg(feature = "album-palette")]
    pub(crate) fn take_palette(&mut self) -> Option<palette::Packet> {
        self.palette.as_mut().and_then(PaletteFeed::take)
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
        let event_player =
            player.filter(|_| matches!(self.subscription, Some(Subscription::Live { .. })));
        if let Some(line) = self.palette.as_mut().and_then(|feed| match feed {
            PaletteFeed::Legacy(client) => client.tick(now, player, available),
            PaletteFeed::Push(client) => client.tick(now, event_player, available),
        }) {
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

    pub fn status_feed(&self) -> &'static str {
        match self.subscription {
            None => "legacy",
            Some(Subscription::Live { .. }) if self.connected() => "events",
            _ => "waiting",
        }
    }

    pub fn player_id(&self) -> Option<&str> {
        match self.subscription {
            None | Some(Subscription::Live { .. }) => self.player.as_deref(),
            _ => None,
        }
    }

    pub fn legacy_readback(&mut self, volume: bool) -> io::Result<()> {
        if self.subscription.is_some() {
            return Ok(());
        }
        self.send(STATUS_QUERY)?;
        if volume && self.power != Some(true) {
            self.send("mixer volume ?")?;
        }
        Ok(())
    }

    pub fn resync(&mut self, now: Instant) -> io::Result<()> {
        if let Some(Subscription::Live {
            seq,
            resync_until: None,
        }) = self.subscription
        {
            self.send_at("c3status1 ?", now)?;
            self.subscription = Some(Subscription::Live {
                seq,
                resync_until: Some(now + SUBSCRIPTION_TIMEOUT),
            });
        }
        Ok(())
    }

    pub fn send(&mut self, command: &str) -> io::Result<()> {
        self.send_at(command, Instant::now())
    }

    fn send_at(&mut self, command: &str, now: Instant) -> io::Result<()> {
        let player = self.player_id().ok_or(io::ErrorKind::NotConnected)?;
        let line = command_line(player, command)?;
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
        if !self.connected() {
            return Ok(());
        }
        if let Some(subscription) = self.subscription {
            return self.tick_subscription(subscription, now);
        }
        if now >= self.next_poll {
            self.next_poll = now + LEGACY_POLL_INTERVAL;
            if self.player.is_none() {
                self.write(b"players 0 100\n", now)?;
            } else {
                self.send_at(STATUS_QUERY, now)?;
                if self.owns_volume && self.power != Some(true) {
                    self.send_at("mixer volume ?", now)?;
                }
            }
        }
        Ok(())
    }

    fn tick_subscription(&mut self, subscription: Subscription, now: Instant) -> io::Result<()> {
        let timed_out = match subscription {
            Subscription::Discover { tries, at } if now >= at => {
                if tries == DISCOVERY_TRIES {
                    true
                } else {
                    self.write(b"players 0 100\n", now)?;
                    self.subscription = Some(Subscription::Discover {
                        tries: tries + 1,
                        at: now + DISCOVERY_INTERVAL,
                    });
                    false
                }
            }
            Subscription::Subscribe => {
                let player = self.player.as_deref().ok_or(io::ErrorKind::NotConnected)?;
                let line = command_line(player, "c3listen1 ?")?;
                self.write(line.as_bytes(), now)?;
                self.subscription = Some(Subscription::Ack {
                    until: now + SUBSCRIPTION_TIMEOUT,
                });
                false
            }
            Subscription::Ack { until } | Subscription::Initial { until } => now >= until,
            Subscription::Live {
                resync_until: Some(until),
                ..
            } => now >= until,
            _ => false,
        };
        if timed_out {
            self.disconnect(now);
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "MA event status not ready",
            ));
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
                    self.tcp_connected(now);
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
            self.tcp_connected(now);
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
                        if palette::Client::is_reply(&line)
                            || palette::PushClient::is_message(&line)
                        {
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
                        if let Some(status) = self.parse(&line, local, now)? {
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

    fn tcp_connected(&mut self, now: Instant) {
        if self.subscription.is_some() {
            self.subscription = Some(Subscription::new(now));
        } else {
            self.retry = RETRY_MIN;
            self.next_poll = now;
        }
    }

    fn disconnect(&mut self, now: Instant) {
        self.stream = None;
        self.connecting = false;
        self.player = None;
        self.power = None;
        if self.subscription.is_some() {
            self.subscription = Some(Subscription::new(now));
        }
        self.rx.clear();
        self.discard_line = false;
        self.tx.clear();
        #[cfg(feature = "album-palette")]
        {
            self.palette_tail = None;
            if let Some(client) = &mut self.palette {
                client.disconnected();
            }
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

    fn parse(&mut self, line: &[u8], local: IpAddr, now: Instant) -> io::Result<Option<MaStatus>> {
        if self.player.is_none() {
            if line.starts_with(b"players ") {
                self.player = discover_player(line, local);
                if self.player.is_some() && self.subscription.is_some() {
                    self.subscription = Some(Subscription::Subscribe);
                }
            }
            return Ok(None);
        }
        if let Some(subscription) = self.subscription {
            return self.parse_event(line, subscription, now);
        }
        let status = parse_status(line, self.player_id().ok_or(io::ErrorKind::NotConnected)?);
        if let Some(power) = status.power {
            self.power = Some(power);
        }
        Ok((status != MaStatus::default()).then_some(status))
    }

    fn parse_event(
        &mut self,
        line: &[u8],
        subscription: Subscription,
        now: Instant,
    ) -> io::Result<Option<MaStatus>> {
        let mut fields = tokens(line);
        if fields.next().as_deref() != self.player.as_deref() {
            return Ok(None);
        }
        match fields.next().as_deref() {
            Some("c3listen1") if matches!(subscription, Subscription::Ack { .. }) => {
                if fields.next().as_deref() != Some("ok") || fields.next().is_some() {
                    // Older MA builds answer the probe with the command text instead of
                    // an acknowledgement. Keep the existing TCP session and fall back
                    // to the proven one-second status polling path. Disconnecting here
                    // strands the player in `waiting`, so volume and transport commands
                    // cannot be sent at all.
                    self.subscription = None;
                    self.retry = RETRY_MIN;
                    self.next_poll = now;
                    self.send_at(STATUS_QUERY, now)?;
                    return Ok(None);
                }
                self.subscription = Some(Subscription::Initial {
                    until: now + SUBSCRIPTION_TIMEOUT,
                });
                Ok(None)
            }
            Some("c3state1") => {
                let Some(seq) = fields.next().and_then(|n| n.parse::<u32>().ok()) else {
                    return Ok(None);
                };
                let ordered = match subscription {
                    Subscription::Initial { .. } => seq == 0,
                    Subscription::Live { seq: prev, .. } => {
                        (1..(1 << 31)).contains(&seq.wrapping_sub(prev))
                    }
                    _ => false,
                };
                if !ordered {
                    return Ok(None);
                }
                match parse_snapshot(fields) {
                    EventSnapshot::Gone => Err(io::Error::new(
                        io::ErrorKind::NotConnected,
                        "MA player disconnected",
                    )),
                    EventSnapshot::Invalid => Ok(None),
                    EventSnapshot::Status(status) => {
                        self.power = status.power;
                        #[cfg(feature = "album-palette")]
                        if let Some(PaletteFeed::Push(client)) = &mut self.palette {
                            client.playback(
                                status.power != Some(false) && status.mode == Some(MaMode::Play),
                            );
                        }
                        self.retry = RETRY_MIN;
                        self.subscription = Some(Subscription::Live {
                            seq,
                            resync_until: None,
                        });
                        Ok(Some(status))
                    }
                }
            }
            _ => Ok(None),
        }
    }
}

fn command_line(player: &str, command: &str) -> io::Result<String> {
    let size = player.len() + command.len() + 2;
    if size > 255 || command.bytes().any(|b| matches!(b, b'\r' | b'\n' | 0)) {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    Ok(format!("{player} {command}\n"))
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

enum EventSnapshot {
    Invalid,
    Gone,
    Status(MaStatus),
}

fn parse_snapshot(fields: impl Iterator<Item = String>) -> EventSnapshot {
    let mut status = MaStatus {
        snapshot: true,
        ..MaStatus::default()
    };
    let mut seen = 0u8;
    let mut connected = None;
    for field in fields {
        let Some((key, value)) = field.split_once(':') else {
            return EventSnapshot::Invalid;
        };
        let bit = match key {
            "player_connected" => {
                connected = parse_bit(value);
                1
            }
            "power" => {
                status.power = parse_bit(value);
                if status.power.is_none() && !value.is_empty() {
                    return EventSnapshot::Invalid;
                }
                2
            }
            "mode" => {
                status.mode = match value {
                    "play" => Some(MaMode::Play),
                    "pause" => Some(MaMode::Pause),
                    "stop" => Some(MaMode::Stop),
                    "" => None,
                    _ => return EventSnapshot::Invalid,
                };
                4
            }
            "mixer volume" => {
                status.volume = value.parse::<u8>().ok().filter(|n| *n <= 100);
                if status.volume.is_none() && !value.is_empty() {
                    return EventSnapshot::Invalid;
                }
                8
            }
            "title" => {
                status.title = bounded(value, 127);
                16
            }
            "artist" => {
                status.artist = bounded(value, 127);
                32
            }
            "album" => {
                status.album = bounded(value, 127);
                64
            }
            "artwork_url" => {
                status.artwork_url = bounded(value, 255);
                128
            }
            _ => return EventSnapshot::Invalid,
        };
        if seen & bit != 0 {
            return EventSnapshot::Invalid;
        }
        seen |= bit;
    }
    if connected == Some(false) {
        return EventSnapshot::Gone;
    }
    if seen != u8::MAX || connected != Some(true) {
        return EventSnapshot::Invalid;
    }
    EventSnapshot::Status(status)
}

fn parse_bit(value: &str) -> Option<bool> {
    match value {
        "0" => Some(false),
        "1" => Some(true),
        _ => None,
    }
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
        let local = "192.0.2.42".parse().unwrap();
        let reply = b"players 0 100 count%3A2 playerid%3Aaaa ip%3A192.0.2.84%3A20 playerid%3A02%3A00%3A00%3A00%3A00%3A42 ip%3A192.0.2.42%3A20";
        let id = discover_player(reply, local).unwrap();
        assert_eq!(id, "02:00:00:00:00:42");
        let line = b"02%3A00%3A00%3A00%3A00%3A42 status - 1 mode%3Aplay power%3A1 mixer%20volume%3A55 playlist_cur_index%3A5 playlist%20index%3A5 title%3AMy%20Song artist%3AArtist playlist%20index%3A6 title%3ANext";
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
        client.tick(now + LEGACY_POLL_INTERVAL).unwrap();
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
    const PLAYER: &str = "02:00:00:00:00:42";
    const ENCODED_PLAYER: &str = "02%3A00%3A00%3A00%3A00%3A42";

    fn subscribe(now: Instant) -> (MaClient, TcpStream, BufReader<TcpStream>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let stream = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        stream.set_nonblocking(true).unwrap();
        let (peer, _) = listener.accept().unwrap();
        peer.set_nodelay(true).unwrap();
        peer.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
        let mut reader = BufReader::new(peer.try_clone().unwrap());
        let mut client = MaClient::new("127.0.0.1".into(), 9090, true).with_event_status(true);
        client.stream = Some(stream);
        client.tcp_connected(now);
        client.tick(now).unwrap();
        expect_wire(&mut reader, "players 0 100\n");
        assert!(
            client
                .parse(
                    b"players 0 100 playerid%3A02%3A00%3A00%3A00%3A00%3A42 ip%3A127.0.0.1%3A42",
                    "127.0.0.1".parse().unwrap(),
                    now,
                )
                .unwrap()
                .is_none()
        );
        assert!(client.player_id().is_none());
        assert_eq!(client.status_feed(), "waiting");
        assert_eq!(
            client.send("button pause").unwrap_err().kind(),
            io::ErrorKind::NotConnected
        );
        client.tick(now).unwrap();
        expect_wire(&mut reader, &format!("{PLAYER} c3listen1 ?\n"));
        assert!(client.player_id().is_none());
        (client, peer, reader)
    }

    fn expect_wire(peer: &mut BufReader<TcpStream>, expected: &str) {
        let mut line = String::new();
        assert_ne!(peer.read_line(&mut line).unwrap(), 0);
        assert_eq!(line, expected);
    }

    fn silent(peer: &TcpStream) {
        peer.set_nonblocking(true).unwrap();
        let mut buf = [0; 128];
        assert_eq!(
            peer.peek(&mut buf).unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
        peer.set_nonblocking(false).unwrap();
    }

    fn event_line(seq: u32, power: &str, mode: &str, volume: &str, title: &str) -> String {
        format!(
            "{ENCODED_PLAYER} c3state1 {seq} player_connected%3A1 power%3A{power} mode%3A{mode} mixer%20volume%3A{volume} title%3A{title} artist%3A album%3A artwork_url%3A"
        )
    }

    fn parse_event_wire(
        client: &mut MaClient,
        line: &str,
        now: Instant,
    ) -> io::Result<Option<MaStatus>> {
        client.parse(line.as_bytes(), "127.0.0.1".parse().unwrap(), now)
    }

    #[test]
    fn event_subscription_is_idle_and_only_authoritative_snapshots_update_state() {
        let now = Instant::now();
        let (mut client, mut peer, mut reader) = subscribe(now);
        let before = event_line(0, "1", "play", "42", "Synthetic");
        assert!(
            parse_event_wire(&mut client, &before, now)
                .unwrap()
                .is_none()
        );
        let fragment = format!("{ENCODED_PLAYER} c3listen1 ok\n");
        peer.write_all(fragment.as_bytes()).unwrap();
        peer.write_all(&before.as_bytes()[..22]).unwrap();
        assert!(client.ready(libc::POLLIN, now).unwrap().is_empty());
        peer.write_all(&[&before.as_bytes()[22..], b"\n"].concat())
            .unwrap();
        let end = Instant::now() + Duration::from_secs(1);
        let status = loop {
            let updates = client.ready(libc::POLLIN, now).unwrap();
            if let Some(update) = updates.into_iter().next() {
                break update;
            }
            assert!(Instant::now() < end);
            std::thread::sleep(Duration::from_millis(1));
        };
        assert!(status.snapshot);
        assert_eq!(status.mode, Some(MaMode::Play));
        assert_eq!(status.volume, Some(42));
        assert_eq!(status.title.as_deref(), Some("Synthetic"));
        assert_eq!(client.player_id(), Some(PLAYER));
        assert_eq!(client.status_feed(), "events");
        for n in 1..=90 {
            client.tick(now + Duration::from_secs(n)).unwrap();
        }
        client.legacy_readback(true).unwrap();
        silent(&peer);
        client.send("button play_pause").unwrap();
        expect_wire(&mut reader, &format!("{PLAYER} button play_pause\n"));
        assert!(
            parse_event_wire(
                &mut client,
                &format!("{ENCODED_PLAYER} mixer volume 99"),
                now
            )
            .unwrap()
            .is_none()
        );
        assert!(
            parse_event_wire(&mut client, &before, now)
                .unwrap()
                .is_none()
        );
        assert!(
            parse_event_wire(&mut client, &event_line(1, "1", "play", "101", ""), now)
                .unwrap()
                .is_none()
        );
        let off = parse_event_wire(&mut client, &event_line(1, "0", "stop", "29", ""), now)
            .unwrap()
            .unwrap();
        assert_eq!(
            (off.power, off.mode, off.volume, off.title),
            (Some(false), Some(MaMode::Stop), Some(29), None)
        );
        silent(&peer);
    }

    #[test]
    fn event_resync_is_one_shot_across_sequence_wrap_and_terminal_loss() {
        let now = Instant::now();
        let (mut client, peer, mut reader) = subscribe(now);
        parse_event_wire(&mut client, &format!("{ENCODED_PLAYER} c3listen1 ok"), now).unwrap();
        assert!(
            parse_event_wire(&mut client, &event_line(1, "1", "pause", "45", ""), now)
                .unwrap()
                .is_none()
        );
        let unknown = parse_event_wire(&mut client, &event_line(0, "", "pause", "", ""), now)
            .unwrap()
            .unwrap();
        assert_eq!((unknown.power, unknown.volume), (None, None));
        client.subscription = Some(Subscription::Live {
            seq: u32::MAX,
            resync_until: None,
        });
        client.resync(now).unwrap();
        client.resync(now + Duration::from_secs(1)).unwrap();
        expect_wire(&mut reader, &format!("{PLAYER} c3status1 ?\n"));
        silent(&peer);
        let live = parse_event_wire(&mut client, &event_line(0, "1", "pause", "45", ""), now)
            .unwrap()
            .unwrap();
        assert_eq!((live.mode, live.volume), (Some(MaMode::Pause), Some(45)));
        assert!(
            parse_event_wire(
                &mut client,
                &event_line(u32::MAX, "1", "play", "99", ""),
                now
            )
            .unwrap()
            .is_none()
        );
        assert_eq!(
            parse_event_wire(
                &mut client,
                &format!("{ENCODED_PLAYER} c3state1 1 player_connected%3A0"),
                now
            )
            .unwrap_err()
            .kind(),
            io::ErrorKind::NotConnected
        );
    }

    #[test]
    fn event_mode_falls_back_to_legacy_queries_on_an_unpatched_server() {
        let now = Instant::now();
        let (mut client, mut peer, mut reader) = subscribe(now);
        peer.write_all(format!("{ENCODED_PLAYER} c3listen1 %3F\n").as_bytes())
            .unwrap();
        assert!(client.ready(libc::POLLIN, now).unwrap().is_empty());
        assert!(client.connected());
        assert_eq!(client.player_id(), Some(PLAYER));
        assert_eq!(client.status_feed(), "legacy");
        expect_wire(&mut reader, &format!("{PLAYER} status - 1 tags:alKd\n"));
        client.tick(now + LEGACY_POLL_INTERVAL).unwrap();
        expect_wire(&mut reader, &format!("{PLAYER} status - 1 tags:alKd\n"));
        drop(peer);
    }

    #[test]
    fn unanswered_discovery_and_resync_have_finite_attempts() {
        let now = Instant::now();
        let (mut client, peer, mut reader) = subscribe(now);
        client.player = None;
        client.subscription = Some(Subscription::new(now));
        for i in 0..DISCOVERY_TRIES {
            client
                .tick(now + DISCOVERY_INTERVAL * u32::from(i))
                .unwrap();
            expect_wire(&mut reader, "players 0 100\n");
        }
        assert_eq!(
            client
                .tick(now + DISCOVERY_INTERVAL * u32::from(DISCOVERY_TRIES))
                .unwrap_err()
                .kind(),
            io::ErrorKind::TimedOut
        );
        assert!(!client.connected());
        drop(reader);
        drop(peer);

        let (mut client, _peer, mut reader) = subscribe(now);
        parse_event_wire(&mut client, &format!("{ENCODED_PLAYER} c3listen1 ok"), now).unwrap();
        parse_event_wire(&mut client, &event_line(0, "1", "play", "35", ""), now).unwrap();
        client.resync(now).unwrap();
        expect_wire(&mut reader, &format!("{PLAYER} c3status1 ?\n"));
        assert_eq!(
            client.tick(now + SUBSCRIPTION_TIMEOUT).unwrap_err().kind(),
            io::ErrorKind::TimedOut
        );
        assert!(!client.connected());
    }
}
