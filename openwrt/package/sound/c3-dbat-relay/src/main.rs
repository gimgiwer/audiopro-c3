#![cfg_attr(not(test), no_std)]
#![cfg_attr(not(test), no_main)]

#[cfg(feature = "album-palette")]
mod palette;
mod policy;
#[cfg(not(test))]
mod sys;

#[cfg(not(test))]
#[link(name = "c")]
unsafe extern "C" {}

#[cfg(not(test))]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    // SAFETY: this standalone process must not unwind into libc.
    unsafe { libc::abort() }
}
