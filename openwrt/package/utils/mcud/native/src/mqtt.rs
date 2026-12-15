use std::collections::VecDeque;
use std::ffi::{CStr, CString};
use std::io;
use std::os::fd::RawFd;
use std::ptr::{self, NonNull};
use std::slice;
use std::time::{Duration, Instant};

use libc::{c_char, c_int, c_short, c_void};

use crate::config::Config;

#[repr(C)]
struct Message {
    id: c_int,
    topic: *const c_char,
    payload: *const u8,
    len: c_int,
    qos: c_int,
    retained: bool,
}

enum Mosquitto {}

#[link(name = "mosquitto")]
unsafe extern "C" {
    fn mosquitto_lib_init() -> c_int;
    fn mosquitto_lib_cleanup() -> c_int;
    fn mosquitto_new(id: *const c_char, clean: bool, data: *mut c_void) -> *mut Mosquitto;
    fn mosquitto_destroy(client: *mut Mosquitto);
    fn mosquitto_username_pw_set(
        client: *mut Mosquitto,
        user: *const c_char,
        password: *const c_char,
    ) -> c_int;
    fn mosquitto_connect_async(
        client: *mut Mosquitto,
        host: *const c_char,
        port: c_int,
        keepalive: c_int,
    ) -> c_int;
    fn mosquitto_disconnect(client: *mut Mosquitto) -> c_int;
    fn mosquitto_socket(client: *mut Mosquitto) -> c_int;
    fn mosquitto_want_write(client: *mut Mosquitto) -> bool;
    fn mosquitto_loop_read(client: *mut Mosquitto, max: c_int) -> c_int;
    fn mosquitto_loop_write(client: *mut Mosquitto, max: c_int) -> c_int;
    fn mosquitto_loop_misc(client: *mut Mosquitto) -> c_int;
    fn mosquitto_connect_callback_set(
        client: *mut Mosquitto,
        callback: unsafe extern "C" fn(*mut Mosquitto, *mut c_void, c_int),
    );
    fn mosquitto_message_callback_set(
        client: *mut Mosquitto,
        callback: unsafe extern "C" fn(*mut Mosquitto, *mut c_void, *const Message),
    );
    fn mosquitto_subscribe(
        client: *mut Mosquitto,
        id: *mut c_int,
        topic: *const c_char,
        qos: c_int,
    ) -> c_int;
    fn mosquitto_publish(
        client: *mut Mosquitto,
        id: *mut c_int,
        topic: *const c_char,
        len: c_int,
        payload: *const u8,
        qos: c_int,
        retained: bool,
    ) -> c_int;
    fn mosquitto_will_set(
        client: *mut Mosquitto,
        topic: *const c_char,
        len: c_int,
        payload: *const u8,
        qos: c_int,
        retained: bool,
    ) -> c_int;
}

const COMMANDS: [&str; 6] = [
    "/player/command",
    "/player/volume/set",
    "/player/source/set",
    "/player/mute/set",
    "/player/ma_volume/set",
    "/player/sleep/set",
];

pub(crate) enum Event {
    Connected,
    Command(String, String),
}

#[derive(Default)]
struct Inbox {
    events: VecDeque<Event>,
}

unsafe extern "C" fn connected(_: *mut Mosquitto, userdata: *mut c_void, status: c_int) {
    if status == 0 {
        // SAFETY: libmosquitto holds Inbox's pinned Box pointer, on this thread only.
        unsafe { &mut *userdata.cast::<Inbox>() }
            .events
            .push_back(Event::Connected);
    }
}

unsafe extern "C" fn received(_: *mut Mosquitto, userdata: *mut c_void, message: *const Message) {
    // SAFETY: both pointers are live for the callback.
    let msg = unsafe { &*message };
    if msg.len <= 0 || msg.len >= 64 || msg.payload.is_null() || msg.topic.is_null() {
        return;
    }
    // SAFETY: libmosquitto gives the message and its lengths for this callback.
    let (topic, bytes) = unsafe {
        (
            CStr::from_ptr(msg.topic),
            slice::from_raw_parts(msg.payload, msg.len as usize),
        )
    };
    if let (Ok(topic), Ok(payload)) = (topic.to_str(), str::from_utf8(bytes)) {
        // SAFETY: this callback owns the only live Inbox reference.
        let inbox = unsafe { &mut *userdata.cast::<Inbox>() };
        if !payload.contains('\0') && inbox.events.len() < 128 {
            inbox
                .events
                .push_back(Event::Command(topic.to_owned(), payload.to_owned()));
        }
    }
}

pub(crate) struct Mqtt {
    client: NonNull<Mosquitto>,
    inbox: NonNull<Inbox>,
    host: CString,
    port: u16,
    prefix: String,
    next_tick: Instant,
    retry: Duration,
    up: bool,
}

impl Mqtt {
    pub fn open(config: &Config, now: Instant) -> io::Result<Self> {
        let cstr = |v: &str| CString::new(v).map_err(|_| io::Error::other("invalid MQTT argument"));
        let host = cstr(&config.mqtt_host)?;
        let user = cstr(&config.mqtt_user)?;
        let password = cstr(&config.mqtt_password)?;
        let topic = cstr(&format!("{}/status", config.prefix))?;
        let inbox = NonNull::from(Box::leak(Box::new(Inbox::default())));
        // SAFETY: one client and one loop thread own library initialization.
        if unsafe { mosquitto_lib_init() } != 0 {
            // SAFETY: we still own the pointer allocated above.
            unsafe { drop(Box::from_raw(inbox.as_ptr())) };
            return Err(io::Error::other("cannot initialize MQTT"));
        }
        // SAFETY: Inbox is live until after the client is destroyed.
        let Some(client) = NonNull::new(unsafe {
            mosquitto_new(c"audiopro_c3_mcud".as_ptr(), true, inbox.as_ptr().cast())
        }) else {
            // SAFETY: no callbacks were installed and initialization was successful.
            unsafe {
                drop(Box::from_raw(inbox.as_ptr()));
                mosquitto_lib_cleanup();
            }
            return Err(io::Error::other("cannot create MQTT client"));
        };
        let mqtt = Self {
            client,
            inbox,
            host,
            port: config.mqtt_port,
            prefix: config.prefix.clone(),
            next_tick: now,
            retry: Duration::from_secs(2),
            up: false,
        };
        // SAFETY: client and input strings are live and libmosquitto copies these arguments.
        unsafe {
            if !user.is_empty()
                && mosquitto_username_pw_set(
                    client.as_ptr(),
                    user.as_ptr(),
                    if password.is_empty() {
                        ptr::null()
                    } else {
                        password.as_ptr()
                    },
                ) != 0
            {
                return Err(io::Error::other("cannot set MQTT credentials"));
            }
            if mosquitto_will_set(
                client.as_ptr(),
                topic.as_ptr(),
                7,
                b"offline".as_ptr(),
                0,
                true,
            ) != 0
            {
                return Err(io::Error::other("cannot set MQTT availability"));
            }
            mosquitto_connect_callback_set(client.as_ptr(), connected);
            mosquitto_message_callback_set(client.as_ptr(), received);
        }
        Ok(mqtt)
    }

    pub fn fd(&self) -> Option<RawFd> {
        // SAFETY: the live client is not moved between threads.
        let fd = unsafe { mosquitto_socket(self.client.as_ptr()) };
        (fd >= 0).then_some(fd)
    }

    pub fn interests(&self) -> c_short {
        // SAFETY: the client is live.
        if unsafe { mosquitto_want_write(self.client.as_ptr()) } {
            libc::POLLIN | libc::POLLOUT
        } else {
            libc::POLLIN
        }
    }

    pub fn tick(&mut self, now: Instant) {
        if now < self.next_tick {
            return;
        }
        // SAFETY: callbacks only append to Inbox; no Rust reference to it is live here.
        unsafe {
            if self.fd().is_none() {
                self.up = false;
                mosquitto_connect_async(
                    self.client.as_ptr(),
                    self.host.as_ptr(),
                    self.port.into(),
                    20,
                );
                self.next_tick = now + self.retry;
                self.retry = (self.retry * 2).min(Duration::from_secs(60));
            } else {
                mosquitto_loop_misc(self.client.as_ptr());
                self.next_tick = now + Duration::from_secs(1);
            }
        }
    }

    pub fn ready(&mut self, events: c_short) {
        // SAFETY: callbacks only append to Inbox, which is not borrowed here.
        unsafe {
            let client = self.client.as_ptr();
            if events & libc::POLLOUT != 0 && mosquitto_loop_write(client, 1) != 0 {
                return;
            }
            if events & (libc::POLLIN | libc::POLLHUP | libc::POLLERR) != 0 {
                mosquitto_loop_read(client, 1);
            }
        }
    }

    pub fn next_event(&mut self) -> Option<Event> {
        // SAFETY: this is outside libmosquitto callbacks, on the loop thread.
        let event = unsafe { self.inbox.as_mut() }.events.pop_front()?;
        if matches!(event, Event::Connected) {
            self.retry = Duration::from_secs(2);
            self.up = true;
        }
        Some(event)
    }

    pub fn publish(&self, suffix: &str, data: &str, retained: bool) {
        if self.up {
            self.publish_topic(&format!("{}{suffix}", self.prefix), data, retained);
        }
    }

    fn publish_topic(&self, topic: &str, data: &str, retained: bool) {
        if let Ok(topic) = CString::new(topic) {
            // SAFETY: the client copies topic and data synchronously.
            unsafe {
                mosquitto_publish(
                    self.client.as_ptr(),
                    ptr::null_mut(),
                    topic.as_ptr(),
                    data.len() as c_int,
                    data.as_ptr(),
                    0,
                    retained,
                );
            }
        }
    }

    pub fn discovery(&self) {
        let prefix = json_string(&self.prefix);
        for line in include_str!("mqtt_discovery.tsv").lines() {
            // The empty retained message removes the obsolete input selector.
            let (topic, template) = line.split_once('\t').unwrap_or((line, ""));
            self.publish_topic(topic, &template.replace("_PREFIX_", &prefix), true);
        }
        for suffix in COMMANDS {
            if let Ok(topic) = CString::new(format!("{}{suffix}", self.prefix)) {
                // SAFETY: the library copies the topic.
                unsafe {
                    mosquitto_subscribe(self.client.as_ptr(), ptr::null_mut(), topic.as_ptr(), 0)
                };
            }
        }
        self.publish("/status", "online", true);
    }

    pub fn command_suffix<'a>(&self, topic: &'a str) -> Option<&'a str> {
        topic
            .strip_prefix(&self.prefix)
            .filter(|suffix| COMMANDS.contains(suffix))
    }
}

impl Drop for Mqtt {
    fn drop(&mut self) {
        self.publish("/status", "offline", true);
        // SAFETY: one instance owns the client, callbacks and library lifecycle.
        unsafe {
            mosquitto_disconnect(self.client.as_ptr());
            mosquitto_loop_write(self.client.as_ptr(), 1);
            mosquitto_destroy(self.client.as_ptr());
            drop(Box::from_raw(self.inbox.as_ptr()));
            mosquitto_lib_cleanup();
        }
    }
}

pub(crate) fn json_string(text: &str) -> String {
    use std::fmt::Write as _;
    let mut out = String::new();
    for ch in text.chars() {
        match ch {
            '"' | '\\' => {
                out.push('\\');
                out.push(ch);
            }
            '\0'..='\u{1f}' => {
                let _ = write!(out, "\\u{:04x}", ch as u32);
            }
            _ => out.push(ch),
        }
    }
    out
}
