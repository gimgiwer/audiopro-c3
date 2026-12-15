use std::fs::{File, OpenOptions};
use std::io;
use std::os::fd::AsRawFd;
use std::os::unix::fs::{FileExt, MetadataExt, OpenOptionsExt};

use crate::panel::Source;

const OWNER: &str = "/tmp/mcud-source.owner";
const LIVE: &str = "/tmp/mcud-source.live";

/// Owns the readable record's exclusive lock as long as this mcud lives.
pub(crate) struct SourceLease {
    live: File,
    _owner: File,
}

impl SourceLease {
    pub(crate) fn open() -> io::Result<Self> {
        let owner = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
            .open(OWNER)?;
        let metadata = owner.metadata()?;
        // SAFETY: geteuid reads process metadata only.
        if !metadata.is_file()
            || metadata.uid() != unsafe { libc::geteuid() }
            || metadata.mode() & 0o077 != 0
        {
            return Err(io::Error::other("invalid source lease owner"));
        }
        lock(&owner)?;

        // Publish a fresh inode only after its exclusive lock and unknown state exist.
        // Simply relocking the old inode could re-expose stale Wi-Fi during startup.
        let temp = format!("{LIVE}.{}", std::process::id());
        let live = OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&temp)?;
        let lease = Self {
            live,
            _owner: owner,
        };
        let result = lock(&lease.live)
            .and_then(|()| lease.set(None))
            .and_then(|()| std::fs::rename(&temp, LIVE));
        if result.is_err() {
            let _ = std::fs::remove_file(&temp);
        }
        result.map(|()| lease)
    }

    pub(crate) fn set(&self, source: Option<Source>) -> io::Result<()> {
        // Single-byte update, no truncate/rename window and no buffering.
        let state = match source {
            Some(Source::Wifi) => b'W',
            Some(Source::Bluetooth) => b'B',
            Some(Source::Aux) => b'A',
            None => b'?',
        };
        self.live.write_all_at(&[state], 0)
    }
}

fn lock(file: &File) -> io::Result<()> {
    // SAFETY: file owns the fd and releasing the fd releases this lock.
    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}
