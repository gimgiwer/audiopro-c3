#![cfg_attr(not(test), no_std)]

#[cfg(not(test))]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    unsafe extern "C" {
        safe fn abort() -> !;
    }
    abort()
}

mod frame;
pub use frame::Reader;

// The C caller owns a zeroed Reader and consumes frame before calling again.
#[unsafe(no_mangle)]
pub extern "C" fn mcud_uart_push(rx: &mut Reader, byte: u8) -> bool {
    rx.push(byte)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn decode(bytes: &[u8]) -> Vec<Vec<u8>> {
        let mut reader = Reader::default();
        let mut frames = Vec::new();
        for &byte in bytes {
            if mcud_uart_push(&mut reader, byte) {
                let end = reader.frame.iter().position(|&b| b == 0).unwrap();
                frames.push(reader.frame[..end].to_vec());
            }
        }
        frames
    }

    #[test]
    fn one_byte_reads_keep_header_and_payload() {
        let frames = decode(b"noiseMCMCU+PLY+PUS\r\n&MCU+PLM+GETMCU+VOL+012\n");
        assert_eq!(frames, [b"MCU+PLY+PUS", b"MCU+PLM+GET", b"MCU+VOL+012"]);
    }

    #[test]
    fn delimiters_end_a_frame_exactly_once() {
        for sep in b"\r\n&" {
            let mut input = b"MCU+PLY+PUS".to_vec();
            assert!(decode(&input).is_empty());
            input.extend([*sep, *sep]);
            assert_eq!(decode(&input), [b"MCU+PLY+PUS"]);
        }
    }

    #[test]
    fn corrupt_frames_cannot_trigger_a_button() {
        for byte in (0..=u8::MAX).filter(|b| !(32..=126).contains(b) && !b"\r\n".contains(b)) {
            let mut input = b"MCU+KEY+001".to_vec();
            input.push(byte);
            input.extend(b"\nMCU+BAT+100\r");
            assert_eq!(decode(&input), [b"MCU+BAT+100"]);
        }
    }

    #[test]
    fn discard_overlong_frame_without_losing_the_next_header() {
        for size in [127, 128, 129, 130, 131, 255, 256, 4096] {
            let mut input = b"MCU+PLY+PUS".to_vec();
            input.resize(size, b'x');
            let mut expected = Vec::new();
            if size == 127 {
                expected.push(input.clone());
            }
            input.extend(b"MCU+MCU+SLV+CHK\r");
            expected.push(b"MCU+SLV+CHK".to_vec());
            assert_eq!(decode(&input), expected);
        }
    }
}
