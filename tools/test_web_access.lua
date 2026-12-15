-- Lua 5.1 offline fixture: actual setup handler, fake UCI/files/processes.
local api = arg[1] or "files/usr/lib/audiopro/setup_api.lua"
local live, lease, clock, output, effects, remain, reads, commit_fails, runs

local function clone(t)
    local c = {}
    for k,v in pairs(t) do c[k] = v end
    return c
end

package.preload.uci = function()
    return {cursor = function()
        local staged = clone(live)
        local k = function(a,b,c) return table.concat({a,b,c}, ".") end
        return {
            get = function(_,a,b,c) return staged[k(a,b,c)] end,
            set = function(_,a,b,c,v)
                effects[#effects+1] = "set " .. k(a,b,c)
                staged[k(a,b,c)] = v
                return true
            end,
            delete = function(_,a,b,c)
                effects[#effects+1] = "delete " .. k(a,b,c)
                staged[k(a,b,c)] = nil
                return true
            end,
            commit = function(_,a)
                assert(a == "wireless")
                if commit_fails then return false end
                live = clone(staged)
                return true
            end,
        }
    end}
end

io.open = function(path, mode)
    if path == "/var/run/c3-setup/deadline" and mode == "r" then
        if not lease then return nil end
        return {read = function() return tostring(lease) end, close = function() end}
    elseif path == "/proc/uptime" and mode == "r" then
        return {read = function() return tostring(clock) .. ".5 1.0" end, close = function() end}
    elseif path == "/var/run/c3-setup/attempt" and mode == "w" then
        effects[#effects+1] = "attempt"
        return {close = function() end}
    end
    error("unexpected file access")
end

io.popen = function(cmd, mode)
    assert(mode == "r" and cmd == "(iwinfo radio0 scan 2>/dev/null || iwinfo phy0-sta0 scan 2>/dev/null)")
    effects[#effects+1] = "scan"
    return {lines = function()
        return coroutine.wrap(function()
            coroutine.yield(' ESSID: "Private \\ name"')
            coroutine.yield(' ESSID: "Private \\ name"')
            coroutine.yield(' ESSID: "<tag>"')
            coroutine.yield(' ESSID: ""')
        end)
    end, close = function() end}
end

os.execute = function(cmd)
    assert(cmd == "(sleep 2 && /sbin/wifi reload) >/dev/null 2>&1 &", "unexpected process")
    runs = runs + 1
end

uhttpd = {
    send = function(s) output[#output+1] = s end,
    recv = function(n)
        reads = reads + 1
        if #remain == 0 then return nil end
        n = math.min(n, 13)
        local fragment = remain:sub(1,n)
        remain = remain:sub(n+1)
        return #fragment, fragment
    end
}

local pfx = "wireless.sta_iface."
local setup = {
    SERVER_ADDR = "10.10.10.254", REMOTE_ADDR = "10.10.10.101",
    HTTP_HOST = "10.10.10.254", HTTP_ORIGIN = "http://10.10.10.254",
    headers = { ["x-c3-setup"] = "1" }, CONTENT_TYPE = "application/x-www-form-urlencoded",
}
local function reset()
    lease, clock, runs, reads, effects, commit_fails = 500, 300, 0, 0, {}, false
    live = {["wireless.ap_iface.disabled"] = "0", [pfx.."ssid"] = "", [pfx.."encryption"] = "none"}
end

local function request(opts, method, query, raw)
    local env = clone(setup)
    for k,v in pairs(opts or {}) do env[k] = v end
    output, remain = {}, (raw or "")
    env.REQUEST_METHOD, env.QUERY_STRING = method, query
    env.CONTENT_LENGTH = env.CONTENT_LENGTH or tostring(#remain)
    handle_request(env)
    return table.concat(output)
end

local function status(reply, code)
    assert(reply:find("Status: " .. code, 1, true), reply)
    assert(reply:find("Cache-Control: no-store", 1, true))
end

local function untouched(expect_reads)
    assert(#effects == 0 and runs == 0 and (reads == 0 or expect_reads))
end

dofile(api)
for _, target in ipairs({
    {SERVER_ADDR="192.0.2.3",REMOTE_ADDR="192.0.2.4"},
    {SERVER_ADDR="192.0.2.3",REMOTE_ADDR="10.10.10.25"},
    {SERVER_ADDR="2001:db8::1",REMOTE_ADDR="2001:db8::2"},
    {REMOTE_ADDR="192.0.2.4"}, {REMOTE_ADDR="10.10.10.254"},
    {REMOTE_ADDR="10.10.10.0"}, {REMOTE_ADDR="10.10.10.255"},
    {HTTP_HOST="different.example",HTTP_ORIGIN="http://different.example"},
    {HTTP_ORIGIN="https://other.invalid"}, {headers={}},
}) do
    reset()
    status(request(target,"POST","connect","ssid=Fixture&security=psk2&key=fixture-123"),403)
    untouched()
end
reset(); lease = nil
status(request({}, "GET", "scan"),403); untouched()
reset(); lease = 300
status(request({}, "GET", "scan"),403); untouched()
reset(); lease = 901
status(request({}, "GET", "scan"),403); untouched()
reset(); live["wireless.ap_iface.disabled"] = "1"
status(request({}, "GET", "scan"),403); untouched()
reset()
status(request({PATH_INFO="/admin"}, "POST", "connect",""),404); untouched()
for _, route in ipairs({"upload","flash_firmware","save_security","save_mqtt","player_toggle","input",
        "trigger_preset","volume","reboot","poweroff","play_stream","reset_wifi","get_config"}) do
    reset()
    status(request({}, "POST", route, "unused"),404); untouched()
end
reset()
status(request({}, "OPTIONS", "connect", ""),404); untouched()
reset()
status(request({}, "GET", "connect", ""),404); untouched()
reset()
local r = request({SERVER_ADDR="::ffff:10.10.10.254",REMOTE_ADDR="::ffff:10.10.10.113",
        HTTP_HOST="setup.audiopro"}, "GET", "scan")
status(r,200)
assert(r:find('<tag>',1,true) and not r:find("Private.*Private"))
assert(#effects == 1 and effects[1] == "scan" and runs == 0)
for raw, code in pairs({
    ["ssid=Fixture&security=psk2&key=short"]=422,
    ["ssid=Fixture&security=sae&key=fixture-123"]=422,
    ["ssid=Fixture&security=sae-mixed&key=fixture-123"]=422,
    ["ssid=Fixture&security=none&key=fixture-123"]=422,
    ["ssid=Fixture&key="]=400,
    ["ssid=Fixture&security=none&key=&key="]=400,
    ["ssid=Fixture%00&security=none&key="]=400,
    ["ssid=%X0&security=none&key="]=400,
    ["ssid=Fixture&security=none&key=&action=flash"]=400,
}) do
    reset()
    status(request({}, "POST", "connect", raw),code); untouched(true)
end
reset()
status(request({CONTENT_LENGTH="600"}, "POST", "connect", ""),400); untouched()
reset()
status(request({CONTENT_LENGTH="200"}, "POST", "connect", "ssid=Fixture"),400); untouched(true)
reset()
live[pfx.."ssid"], live[pfx.."encryption"], live[pfx.."key"] = "Fixture", "sae", "old-fixture"
status(request({}, "POST", "connect", "ssid=Fixture&security=psk2&key=fixture-123"),422)
untouched(true); assert(live[pfx.."encryption"] == "sae" and live[pfx.."key"] == "old-fixture")
reset()
live[pfx.."bssid"], live["wireless.radio0.scan_list"] = "stale", "stale"
r = request({}, "POST", "connect", "ssid=Fixture+Wi-Fi&security=psk2&key=fixture%2B%21123")
status(r,200)
assert(live[pfx.."ssid"] == "Fixture Wi-Fi" and live[pfx.."key"] == "fixture+!123")
assert(live[pfx.."encryption"] == "psk2" and live[pfx.."bssid"] == nil)
assert(live["wireless.radio0.scan_list"] == nil and live["wireless.ap_iface.disabled"] == "1")
assert(not r:find("fixture",1,true) and runs == 1)
reset()
local hex = string.rep("a",64)
status(request({}, "POST", "connect", "ssid=RawHex&security=psk2&key=" .. hex),200)
assert(live[pfx.."key"] == hex and runs == 1)
reset()
live[pfx.."key"] = "saved-fixture"
status(request({}, "POST", "connect", "ssid=OpenFixture&security=none&key="),200)
assert(live[pfx.."encryption"] == "none" and live[pfx.."key"] == nil and runs == 1)
reset(); commit_fails = true
status(request({}, "POST", "connect", "ssid=Fixture&security=psk2&key=fixture-123"),500)
assert(live[pfx.."ssid"] == "" and live["wireless.ap_iface.disabled"] == "0" and runs == 0)
print("PASS: setup lease/AP scope, no LAN/admin/legacy effects, WPA2, hex PSK, explicit open, WPA3 refusal, commit failure")
