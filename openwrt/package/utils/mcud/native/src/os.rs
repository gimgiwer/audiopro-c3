use std::collections::VecDeque;
use std::ffi::CString;
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::mem::MaybeUninit;
use std::os::fd::{AsRawFd, RawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{FileTypeExt, MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

const FIFO_LIMIT: usize = 127;
const IO_BURST: usize = 2048;
const UART_TX_LIMIT: usize = 4096;

pub struct Uart {
    file: File,
    tx: VecDeque<u8>,
}

impl Uart {
    pub fn open(path: &Path) -> io::Result<Self> {
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .custom_flags(libc::O_NONBLOCK | libc::O_NOCTTY)
            .open(path)?;
        let fd = file.as_raw_fd();
        let mut termios = MaybeUninit::uninit();
        // SAFETY: fd is live and tcgetattr initializes termios on success.
        cvt(unsafe { libc::tcgetattr(fd, termios.as_mut_ptr()) })?;
        // SAFETY: tcgetattr returned success.
        let mut termios = unsafe { termios.assume_init() };
        // SAFETY: both speed setters take a valid termios pointer.
        cvt(unsafe { libc::cfsetospeed(&mut termios, libc::B57600) })?;
        // SAFETY: termios remains initialized and writable.
        cvt(unsafe { libc::cfsetispeed(&mut termios, libc::B57600) })?;
        termios.c_cflag &=
            !(libc::CSIZE | libc::PARENB | libc::PARODD | libc::CSTOPB | libc::CRTSCTS);
        termios.c_cflag |= libc::CS8 | libc::CLOCAL | libc::CREAD;
        termios.c_lflag &= !(libc::ICANON | libc::ECHO | libc::ECHOE | libc::ISIG | libc::IEXTEN);
        termios.c_iflag &= !(libc::IGNBRK
            | libc::BRKINT
            | libc::PARMRK
            | libc::ISTRIP
            | libc::INLCR
            | libc::IGNCR
            | libc::ICRNL
            | libc::IXON
            | libc::IXOFF
            | libc::IXANY);
        termios.c_oflag &= !libc::OPOST;
        termios.c_cc[libc::VMIN] = 0;
        termios.c_cc[libc::VTIME] = 0;
        // SAFETY: fd is live and termios contains a valid configuration.
        unsafe {
            libc::tcflush(fd, libc::TCIFLUSH);
            cvt(libc::tcsetattr(fd, libc::TCSANOW, &termios))?;
        }
        Ok(Self {
            file,
            tx: VecDeque::new(),
        })
    }

    pub fn fd(&self) -> RawFd {
        self.file.as_raw_fd()
    }

    pub fn poll_events(&self) -> libc::c_short {
        libc::POLLIN | if self.tx.is_empty() { 0 } else { libc::POLLOUT }
    }

    pub fn queue(&mut self, data: &[u8]) -> io::Result<()> {
        if data.len() > UART_TX_LIMIT - self.tx.len() {
            return Err(io::Error::other("UART transmit queue full"));
        }
        self.tx.extend(data);
        self.flush()
    }

    fn flush(&mut self) -> io::Result<()> {
        while !self.tx.is_empty() {
            let (nonempty, _) = self.tx.as_slices();
            match self.file.write(nonempty) {
                Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
                Ok(n) => {
                    self.tx.drain(..n);
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => return Ok(()),
                Err(e) => return Err(e),
            }
        }
        Ok(())
    }

    pub fn ready(&mut self, events: libc::c_short) -> io::Result<Vec<u8>> {
        if events & (libc::POLLERR | libc::POLLHUP | libc::POLLNVAL) != 0 {
            return Err(io::ErrorKind::BrokenPipe.into());
        }
        if events & libc::POLLOUT != 0 {
            self.flush()?;
        }
        if events & libc::POLLIN != 0 {
            read_burst(&mut self.file)
        } else {
            Ok(Vec::new())
        }
    }
}

pub struct Fifo {
    file: File,
    path: PathBuf,
    line: Vec<u8>,
    oversized: bool,
}

impl Fifo {
    pub fn open(path: &Path) -> io::Result<Self> {
        let cpath = CString::new(path.as_os_str().as_bytes())?;
        // SAFETY: cpath is a valid NUL-terminated pathname.
        if unsafe { libc::mkfifo(cpath.as_ptr(), 0o666) } != 0 {
            let error = io::Error::last_os_error();
            if error.kind() != io::ErrorKind::AlreadyExists {
                return Err(error);
            }
        }
        if !path.symlink_metadata()?.file_type().is_fifo() {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "not a FIFO"));
        }
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
            .open(path)?;
        if !file.metadata()?.file_type().is_fifo() {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "not a FIFO"));
        }
        Ok(Self {
            file,
            path: path.into(),
            line: Vec::new(),
            oversized: false,
        })
    }

    pub fn fd(&self) -> RawFd {
        self.file.as_raw_fd()
    }

    pub fn ready(&mut self) -> io::Result<Vec<String>> {
        let mut lines = Vec::new();
        for b in read_burst(&mut self.file)? {
            if matches!(b, b'\r' | b'\n') {
                if !self.oversized
                    && !self.line.is_empty()
                    && let Ok(line) = std::str::from_utf8(&self.line)
                {
                    lines.push(line.to_owned());
                }
                self.line.clear();
                self.oversized = false;
            } else if b == 0 || self.line.len() == FIFO_LIMIT {
                // Don't execute a cropped command.
                self.oversized = true;
            } else if !self.oversized {
                self.line.push(b);
            }
        }
        Ok(lines)
    }
}

impl Drop for Fifo {
    fn drop(&mut self) {
        if let (Ok(open), Ok(path)) = (self.file.metadata(), self.path.symlink_metadata())
            && open.dev() == path.dev()
            && open.ino() == path.ino()
        {
            let _ = std::fs::remove_file(&self.path);
        }
    }
}

pub struct Watchdog(File);

impl Watchdog {
    pub fn open(path: &Path) -> io::Result<Self> {
        OpenOptions::new()
            .write(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(path)
            .map(Self)
    }

    pub fn ping(&mut self) -> io::Result<()> {
        self.0.write_all(b"1")
    }

    pub fn disarm(mut self) -> io::Result<()> {
        self.0.write_all(b"V")
    }
}

fn cvt(result: libc::c_int) -> io::Result<()> {
    if result < 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(())
    }
}

fn read_burst(input: &mut File) -> io::Result<Vec<u8>> {
    let mut buffer = [0; IO_BURST];
    loop {
        match input.read(&mut buffer) {
            Ok(n) => return Ok(buffer[..n].to_vec()),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => return Ok(Vec::new()),
            Err(e) => return Err(e),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::CStr;
    use std::os::fd::FromRawFd;

    #[test]
    fn uart_uses_raw_57600_and_passes_bytes_both_ways() {
        let (mut master, mut slave) = (-1, -1);
        let mut path = [0; 128];
        // SAFETY: all writable outputs are live; null attributes request defaults.
        assert_eq!(
            unsafe {
                libc::openpty(
                    &mut master,
                    &mut slave,
                    path.as_mut_ptr(),
                    std::ptr::null(),
                    std::ptr::null(),
                )
            },
            0
        );
        // SAFETY: openpty returned two new descriptors and terminated the path.
        let (mut master, _slave, path) = unsafe {
            (
                File::from_raw_fd(master),
                File::from_raw_fd(slave),
                Path::new(std::ffi::OsStr::from_bytes(
                    CStr::from_ptr(path.as_ptr()).to_bytes(),
                )),
            )
        };
        let mut tty = Uart::open(path).unwrap();
        let mut attrs = MaybeUninit::uninit();
        // SAFETY: tty.fd() remains open; tcgetattr initializes attrs.
        assert_eq!(unsafe { libc::tcgetattr(tty.fd(), attrs.as_mut_ptr()) }, 0);
        // SAFETY: tcgetattr succeeded.
        let attrs = unsafe { attrs.assume_init() };
        // SAFETY: attrs is initialized.
        assert_eq!(unsafe { libc::cfgetispeed(&attrs) }, libc::B57600);
        assert_eq!(attrs.c_lflag & (libc::ICANON | libc::ECHO), 0);
        assert_eq!(attrs.c_iflag & (libc::ICRNL | libc::IGNCR), 0);
        master.write_all(b"MCU+PLY+PUS\r\n").unwrap();
        let mut poll_fd = libc::pollfd {
            fd: tty.fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        // SAFETY: poll_fd is writable and its fd remains open.
        assert_eq!(unsafe { libc::poll(&mut poll_fd, 1, 200) }, 1);
        assert_eq!(tty.ready(poll_fd.revents).unwrap(), b"MCU+PLY+PUS\r\n");
        tty.queue(b"AXX+VOL+050\n").unwrap();
        let mut got = [0; 12];
        let mut master_poll = libc::pollfd {
            fd: master.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        // SAFETY: master_poll is writable and its fd remains open.
        assert_eq!(unsafe { libc::poll(&mut master_poll, 1, 200) }, 1);
        master.read_exact(&mut got).unwrap();
        assert_eq!(&got, b"AXX+VOL+050\n");
    }

    #[test]
    fn fifo_assembles_lines_and_rejects_overlong_commands() {
        let mut path_buf = std::env::temp_dir()
            .join("mcud-fifo-test.XXXXXX")
            .into_os_string();
        let mut path_bytes = std::mem::take(&mut path_buf).into_encoded_bytes();
        path_bytes.push(0);
        // SAFETY: the mutable buffer is NUL terminated and holds the template.
        let tmp = unsafe { libc::mkdtemp(path_bytes.as_mut_ptr().cast()) };
        assert!(!tmp.is_null());
        // SAFETY: mkdtemp returned the same NUL-terminated buffer.
        let dir = Path::new(std::ffi::OsStr::from_bytes(
            unsafe { CStr::from_ptr(tmp) }.to_bytes(),
        ));
        let path = dir.join("input");
        let mut fifo = Fifo::open(&path).unwrap();
        let mut writer = OpenOptions::new().write(true).open(&path).unwrap();
        writer.write_all(b"AXX+VOL+").unwrap();
        assert!(fifo.ready().unwrap().is_empty());
        let mut commands = b"055\r\nMCU+PLY-PLA\n".to_vec();
        commands.extend([b'X'; FIFO_LIMIT + 1]);
        commands.extend(b"\nAXX+STA+GET\r");
        writer.write_all(&commands).unwrap();
        assert_eq!(
            fifo.ready().unwrap(),
            ["AXX+VOL+055", "MCU+PLY-PLA", "AXX+STA+GET"]
        );
        drop(fifo);
        assert!(!path.exists());
        std::fs::remove_dir(dir).unwrap();
    }
}
