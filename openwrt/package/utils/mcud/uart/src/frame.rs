#[repr(C)]
pub struct Reader {
    tail: u32,
    used: u8,
    pub(crate) frame: [u8; 128],
}

const HEADER: &[u8; 4] = b"MCU+";

impl Default for Reader {
    fn default() -> Self {
        Self {
            tail: 0,
            used: 0,
            frame: [0; 128],
        }
    }
}

impl Reader {
    pub(crate) fn push(&mut self, byte: u8) -> bool {
        let rx = self;
        let len = match byte {
            b'\r' | b'\n' | b'&' => {
                rx.tail = 0;
                core::mem::take(&mut rx.used)
            }
            b' '..=b'~' => {
                rx.tail = (rx.tail << 8) | u32::from(byte);
                if rx.tail != u32::from_be_bytes(*HEADER) {
                    if rx.used != 0 {
                        if let Some(slot) = rx.frame.get_mut(usize::from(rx.used)) {
                            *slot = byte;
                        }
                        rx.used = rx.used.saturating_add(1);
                    }
                    return false;
                }
                rx.frame[..4].copy_from_slice(HEADER);
                // The previous frame already counted the first three header bytes.
                core::mem::replace(&mut rx.used, 4).saturating_sub(3)
            }
            _ => {
                rx.used = 0;
                rx.tail = 0;
                return false;
            }
        };
        let len = usize::from(len);
        if len <= HEADER.len() || len >= rx.frame.len() {
            return false;
        }
        rx.frame[len] = 0;
        true
    }
}
