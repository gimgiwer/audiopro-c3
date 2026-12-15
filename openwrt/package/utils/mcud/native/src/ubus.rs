use std::cell::Cell;
use std::ffi::{CStr, CString};
use std::io;
use std::os::fd::RawFd;
use std::ptr::{self, NonNull};
use std::slice;

use libc::{c_char, c_int, c_uint, c_ulong, c_void};

const READ: c_uint = 1;
const BLOCKING: c_uint = 8;
const STRING: c_int = 3;
const INT: c_int = 5;
const BOOL: c_int = 7;

pub(crate) const OK: c_int = 0;
pub(crate) const INVALID: c_int = 2;
pub(crate) const NOT_FOUND: c_int = 4;
pub(crate) const NOT_SUPPORTED: c_int = 8;
const FAILED: c_int = 9;

#[repr(C)]
struct Link {
    next: *mut Link,
    prev: *mut Link,
}

#[repr(C)]
struct AvlNode {
    list: Link,
    parent: *mut Self,
    left: *mut Self,
    right: *mut Self,
    key: *const c_void,
    balance: i8,
    leader: bool,
}

#[repr(C)]
struct AvlTree {
    list: Link,
    root: *mut AvlNode,
    count: c_uint,
    allow_dups: bool,
    compare: Option<unsafe extern "C" fn(*const c_void, *const c_void, *mut c_void) -> c_int>,
    compare_context: *mut c_void,
}

#[repr(C)]
struct UloopFd {
    callback: Option<unsafe extern "C" fn(*mut Self, c_uint)>,
    fd: c_int,
    eof: bool,
    error: bool,
    registered: bool,
    flags: u8,
}

// Only the prefix through sock is accessed; libubus allocates the full context.
#[repr(C)]
struct Context {
    requests: Link,
    objects: AvlTree,
    pending: Link,
    sock: UloopFd,
}

#[repr(C)]
struct Object {
    avl: AvlNode,
    name: *const c_char,
    id: u32,
    path: *const c_char,
    kind: *mut ObjectType,
    subscribe: Option<unsafe extern "C" fn(*mut Context, *mut Self)>,
    has_subscribers: bool,
    methods: *const Method,
    n_methods: c_int,
}

#[repr(C)]
struct ObjectType {
    name: *const c_char,
    id: u32,
    methods: *const Method,
    n_methods: c_int,
}

#[repr(C)]
struct Method {
    name: *const c_char,
    callback: Option<
        unsafe extern "C" fn(
            *mut Context,
            *mut Object,
            *mut c_void,
            *const c_char,
            *const u8,
        ) -> c_int,
    >,
    mask: c_ulong,
    tags: c_ulong,
    policy: *const Policy,
    n_policy: c_int,
}

#[derive(Clone, Copy)]
#[repr(C)]
struct Policy {
    name: *const c_char,
    kind: c_int,
}

#[repr(C)]
struct Blob {
    head: *mut u8,
    grow: Option<unsafe extern "C" fn(*mut Self, c_int) -> bool>,
    len: c_int,
    data: *mut c_void,
}

#[link(name = "ubus")]
unsafe extern "C" {
    fn ubus_connect(path: *const c_char) -> *mut Context;
    fn ubus_add_object(ctx: *mut Context, object: *mut Object) -> c_int;
    fn ubus_free(ctx: *mut Context);
    fn ubus_send_reply(ctx: *mut Context, request: *mut c_void, message: *mut u8) -> c_int;
    fn ubus_send_event(ctx: *mut Context, name: *const c_char, message: *mut u8) -> c_int;
}

#[link(name = "ubox")]
unsafe extern "C" {
    static mut uloop_handle_sigchld: bool;
    fn uloop_init() -> c_int;
    fn uloop_run_timeout(timeout: c_int) -> c_int;
    fn uloop_fd_add(fd: *mut UloopFd, flags: c_uint) -> c_int;
    fn uloop_done();
    fn blob_buf_init(buf: *mut Blob, kind: c_int) -> c_int;
    fn blob_buf_free(buf: *mut Blob);
    fn blobmsg_parse(
        policy: *const Policy,
        count: c_int,
        output: *mut *const u8,
        data: *const u8,
        len: c_uint,
    ) -> c_int;
    fn blobmsg_add_field(
        buf: *mut Blob,
        kind: c_int,
        name: *const c_char,
        data: *const u8,
        len: c_uint,
    ) -> c_int;
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Rpc {
    Status,
    BatteryStatus,
    Volume,
    Source,
    Mute,
    Network,
    PowerPolicy,
    Preset,
    Transport,
    PowerOff,
}

const fn policy(name: &CStr, kind: c_int) -> Policy {
    Policy {
        name: name.as_ptr(),
        kind,
    }
}

const POWER: [Policy; 6] = [
    policy(c"keepalive_sec", INT),
    policy(c"auto_sleep_min", INT),
    policy(c"sleep_on_no_network", INT),
    policy(c"no_network_timeout_min", INT),
    policy(c"sleep_in_aux", INT),
    policy(c"sleep_in_bt", INT),
];

const VOLUME_POLICY: [Policy; 1] = [policy(c"volume", INT)];
const SOURCE_POLICY: [Policy; 1] = [policy(c"source", STRING)];
const MUTE_POLICY: [Policy; 1] = [policy(c"mute", INT)];
const PRESET_POLICY: [Policy; 1] = [policy(c"preset", INT)];
const TRANSPORT_POLICY: [Policy; 1] = [policy(c"cmd", STRING)];
const NETWORK_POLICY: [Policy; 3] = [
    policy(c"state", STRING),
    policy(c"link", STRING),
    policy(c"error", STRING),
];

type MethodInfo = (&'static CStr, Rpc, &'static [Policy]);

const METHOD_COUNT: usize = 10;

fn methods() -> [MethodInfo; METHOD_COUNT] {
    [
        (c"status", Rpc::Status, &[]),
        (c"set_volume", Rpc::Volume, &VOLUME_POLICY),
        (c"set_source", Rpc::Source, &SOURCE_POLICY),
        (c"set_mute", Rpc::Mute, &MUTE_POLICY),
        (c"set_network_state", Rpc::Network, &NETWORK_POLICY),
        (c"set_power_policy", Rpc::PowerPolicy, &POWER),
        (c"trigger_preset", Rpc::Preset, &PRESET_POLICY),
        (c"transport", Rpc::Transport, &TRANSPORT_POLICY),
        (c"poweroff", Rpc::PowerOff, &[]),
        // Optional append-only entry; the default registered surface is unchanged.
        (c"battery_status", Rpc::BatteryStatus, &[]),
    ]
}

#[derive(Clone, Copy)]
pub(crate) enum Arg<'a> {
    Int(i32),
    Text(&'a str),
    Missing,
}

pub(crate) struct Reply(Blob);

impl Reply {
    fn new() -> Self {
        Self(Blob {
            head: ptr::null_mut(),
            grow: None,
            len: 0,
            data: ptr::null_mut(),
        })
    }

    pub fn int(&mut self, name: &CStr, value: i32) {
        self.add(name, INT, &value.to_be_bytes());
    }

    pub fn bool(&mut self, name: &CStr, value: bool) {
        self.add(name, BOOL, &[u8::from(value)]);
    }

    pub fn text(&mut self, name: &CStr, value: &str) {
        if let Ok(value) = CString::new(value) {
            self.add(name, STRING, value.as_bytes_with_nul());
        }
    }

    fn add(&mut self, name: &CStr, kind: c_int, bytes: &[u8]) {
        // SAFETY: libubox accepts a zeroed blob and copies the inputs.
        unsafe {
            if self.0.head.is_null() && blob_buf_init(&mut self.0, 0) != 0 {
                return;
            }
            blobmsg_add_field(
                &mut self.0,
                kind,
                name.as_ptr(),
                bytes.as_ptr(),
                bytes.len() as u32,
            );
        }
    }
}

impl Drop for Reply {
    fn drop(&mut self) {
        // SAFETY: this buffer belongs to this Reply.
        unsafe { blob_buf_free(&mut self.0) }
    }
}

type Handler<'a> = dyn FnMut(Rpc, &[Arg<'_>], &mut Reply) -> c_int + 'a;

struct Call<'a>(&'a mut Handler<'a>);

thread_local! {
    static DISPATCH: Cell<*mut c_void> = const { Cell::new(ptr::null_mut()) };
}

unsafe extern "C" fn dispatch(
    ctx: *mut Context,
    _object: *mut Object,
    req: *mut c_void,
    method: *const c_char,
    message: *const u8,
) -> c_int {
    if method.is_null() {
        return FAILED;
    }
    let dispatch = DISPATCH.replace(ptr::null_mut());
    if dispatch.is_null() {
        return FAILED;
    }
    // SAFETY: libubus keeps method and blob alive for the callback.
    let result = unsafe { handle(ctx, req, CStr::from_ptr(method), message, dispatch.cast()) };
    DISPATCH.set(dispatch);
    result
}

unsafe fn handle(
    ctx: *mut Context,
    req: *mut c_void,
    method: &CStr,
    message: *const u8,
    dispatch: *mut Call<'_>,
) -> c_int {
    let Some((_, rpc, policy)) = methods().into_iter().find(|(name, _, _)| *name == method) else {
        return NOT_FOUND;
    };
    let mut args = [Arg::Missing; 6];
    if !policy.is_empty() && !message.is_null() {
        // SAFETY: libubus validated the outer blob and owns it for this callback.
        let raw_len = unsafe { blob_len(message) };
        let mut attrs = [ptr::null(); 6];
        // SAFETY: policy and attrs both cover policy.len() entries.
        let rc = unsafe {
            blobmsg_parse(
                policy.as_ptr(),
                policy.len() as c_int,
                attrs.as_mut_ptr(),
                message.add(4),
                raw_len.saturating_sub(4) as u32,
            )
        };
        if rc != 0 {
            return INVALID;
        }
        for ((kind, attr), arg) in policy.iter().zip(attrs).zip(&mut args) {
            if !attr.is_null() {
                // SAFETY: each attribute was validated by blobmsg_parse.
                *arg = unsafe { decode_arg(attr, kind.kind) };
            }
        }
    }
    let mut reply = Reply::new();
    // SAFETY: the dispatch borrow lives for this loop iteration. Reentry is disabled.
    let status = unsafe { ((*dispatch).0)(rpc, &args[..policy.len()], &mut reply) };
    if status == OK && !reply.0.head.is_null() {
        // SAFETY: req is still live and libubus consumes the reply synchronously.
        unsafe { ubus_send_reply(ctx, req, reply.0.head) }
    } else {
        status
    }
}

unsafe fn blob_len(attr: *const u8) -> usize {
    // SAFETY: callers hold an attribute with at least the 4-byte header.
    let header = unsafe { ptr::read_unaligned(attr.cast::<u32>()) };
    (u32::from_be(header) & 0x00ff_ffff) as usize
}

unsafe fn decode_arg<'a>(attr: *const u8, kind: c_int) -> Arg<'a> {
    // SAFETY: blobmsg_parse has checked name header, alignment, type and length.
    let raw = unsafe { slice::from_raw_parts(attr, blob_len(attr)) };
    let Some(name) = raw.get(4..6) else {
        return Arg::Missing;
    };
    let name_len = usize::from(u16::from_be_bytes([name[0], name[1]]));
    let offset = 4 + (name_len + 3).next_multiple_of(4);
    match (kind, raw.get(offset..)) {
        (INT, Some([a, b, c, d])) => Arg::Int(i32::from_be_bytes([*a, *b, *c, *d])),
        (STRING, Some(bytes)) => CStr::from_bytes_with_nul(bytes)
            .ok()
            .and_then(|s| s.to_str().ok())
            .map_or(Arg::Missing, Arg::Text),
        _ => Arg::Missing,
    }
}

pub(crate) struct Ubus {
    context: NonNull<Context>,
    object: NonNull<Object>,
    kind: NonNull<ObjectType>,
    methods: NonNull<[Method; METHOD_COUNT]>,
}

impl Ubus {
    pub fn open(battery_telemetry: bool) -> io::Result<Self> {
        // SAFETY: global uloop is used by this one process thread.
        if unsafe {
            uloop_handle_sigchld = false;
            uloop_init()
        } != 0
        {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: libubus owns initialization of the opaque context.
        let Some(context) = NonNull::new(unsafe { ubus_connect(ptr::null()) }) else {
            // SAFETY: no other application component owns uloop.
            unsafe { uloop_done() };
            return Err(io::Error::other("cannot connect to ubus"));
        };
        let methods = NonNull::from(Box::leak(Box::new(methods().map(|(name, _, policy)| {
            Method {
                name: name.as_ptr(),
                callback: Some(dispatch),
                mask: 0,
                tags: 0,
                policy: policy.as_ptr(),
                n_policy: policy.len() as c_int,
            }
        }))));
        let method_ptr = methods.as_ptr().cast::<Method>();
        let n_methods = (METHOD_COUNT - usize::from(!battery_telemetry)) as c_int;
        let kind = NonNull::from(Box::leak(Box::new(ObjectType {
            name: c"mcud".as_ptr(),
            id: 0,
            methods: method_ptr,
            n_methods,
        })));
        // SAFETY: the C object starts as all null links/callbacks and zero scalars.
        let mut object: Box<Object> = Box::new(unsafe { std::mem::zeroed() });
        object.name = c"mcud".as_ptr();
        object.methods = method_ptr;
        object.n_methods = n_methods;
        object.kind = kind.as_ptr();
        let object = NonNull::from(Box::leak(object));
        let bus = Self {
            context,
            object,
            kind,
            methods,
        };
        // SAFETY: these pointers are stable and Rust only frees them after ubus_free.
        unsafe {
            let socket = &raw mut (*context.as_ptr()).sock;
            if uloop_fd_add(socket, READ | BLOCKING) != 0
                || ubus_add_object(context.as_ptr(), object.as_ptr()) != OK
            {
                return Err(io::Error::other("cannot register mcud on ubus"));
            }
        }
        Ok(bus)
    }

    pub fn fd(&self) -> RawFd {
        // SAFETY: the context is valid until Drop.
        unsafe { (*self.context.as_ptr()).sock.fd }
    }

    pub fn failed(&self) -> bool {
        // SAFETY: the socket prefix lives in this context until Drop.
        let sock = unsafe { &(*self.context.as_ptr()).sock };
        sock.eof || sock.error || sock.fd < 0
    }

    pub fn drain(&mut self, f: &mut Handler<'_>) {
        let mut call = Call(f);
        DISPATCH.set((&raw mut call).cast());
        // SAFETY: all C callbacks on this thread finish before uloop returns.
        unsafe { uloop_run_timeout(0) };
        DISPATCH.set(ptr::null_mut());
    }

    pub fn event(&self, name: &CStr, fill: impl FnOnce(&mut Reply)) {
        let mut reply = Reply::new();
        fill(&mut reply);
        if !reply.0.head.is_null() {
            // SAFETY: libubus reads the blob synchronously and makes its own copy.
            unsafe { ubus_send_event(self.context.as_ptr(), name.as_ptr(), reply.0.head) };
        }
    }
}

impl Drop for Ubus {
    fn drop(&mut self) {
        // SAFETY: context and its registered C object still have valid addresses.
        unsafe {
            ubus_free(self.context.as_ptr());
            drop(Box::from_raw(self.object.as_ptr()));
            drop(Box::from_raw(self.kind.as_ptr()));
            drop(Box::from_raw(self.methods.as_ptr()));
            uloop_done();
        }
    }
}
