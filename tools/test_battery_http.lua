-- Lua 5.1 fixture using the real request handler, with every effect mocked.
local config, rpc, response, calls, auth_enabled
local secret = ("7a"):rep(32)
local auth, peer, listener = "C3Battery " .. secret, "192.0.2.20", "192.0.2.10"
local config_good = "peer=" .. peer .. "\nlistener=" .. listener .. "\ntoken=" .. secret .. "\n"
local empty = '{"percent":null,"external_power":null,"sample_age_s":null,"mcu_low":false}'
local fresh = '{"percent":15,"external_power":false,"sample_age_s":12,"mcu_low":true}'
local stale = '{"percent":15,"external_power":false,"sample_age_s":421,"mcu_low":false}'

package.preload.uci = function()
    return {cursor = function()
        return {get = function(_, file, section, option)
            if file == "mcud" and section == "main" and option == "auth_enabled" then
                return auth_enabled
            end
        end}
    end}
end

local function bounded_file(data, expected)
    if not data then return nil end
    return {
        read = function(_, n)
            assert(n == expected and type(n) == "number", "unbounded read")
            return data:sub(1, n)
        end,
        close = function() end,
    }
end

io.open = function(path, mode)
    assert(path == "/etc/c3-battery/reader" and mode == "r", "unexpected file access")
    return bounded_file(config, 161)
end
io.popen = function(command, mode)
    assert(command == "/bin/ubus -S -t 1 call mcud battery_status 2>/dev/null" and mode == "r")
    calls = calls + 1
    return bounded_file(rpc, 257)
end
os.execute = function() error("unexpected command") end
os.remove = function() error("unexpected write") end
uhttpd = {
    send = function(s) response[#response + 1] = s end,
    recv = function() error("unexpected body read") end,
}

local function wrap(payload)
    return '{"payload":"' .. payload:gsub('"', [=[\"]=]) .. '"}\n'
end

local function request(change)
    local env = {
        REQUEST_URI = "/api/battery", PATH_INFO = "/battery", REQUEST_METHOD = "GET",
        QUERY_STRING = "", HTTPS = "on", REMOTE_ADDR = peer, SERVER_ADDR = listener,
        HTTP_AUTHORIZATION = auth,
    }
    for k, v in pairs(change or {}) do env[k] = v end
    response, calls = {}, 0
    handle_request(env)
    local output = table.concat(response)
    assert(not output:find(secret, 1, true), "credential disclosed")
    assert(not output:find("Location:", 1, true), "route redirected")
    local status = tonumber(output:match("^Status: (%d+)"))
    local body = output:match("\r\n\r\n(.*)$")
    return status, body, output
end

local function expect(change, status, call_count, body)
    local actual, actual_body, response_text = request(change)
    assert(status == actual, "unexpected status " .. tostring(actual))
    assert(call_count == calls, "unexpected ubus access")
    if body then assert(actual_body == body, "unexpected response body") end
    if status == 200 or status == 503 then assert(response_text:find("Cache-Control: no-store", 1, true)) end
end

dofile(arg[1] or "files/www/api.lua")
auth_enabled = "0"
rpc = wrap(fresh)
expect(nil, 404, 0)
config = config_good
for _, change in ipairs({
    {HTTPS = false, HTTP_X_FORWARDED_PROTO = "https"},
    {REMOTE_ADDR = listener, HTTP_X_FORWARDED_FOR = peer, headers = {["x-forwarded-for"] = peer}},
    {REMOTE_ADDR = "2001:db8::1"},
    {SERVER_ADDR = peer, HTTP_HOST = listener},
    {SERVER_ADDR = "10.10.10.254"},
    {REMOTE_ADDR = "192.00.2.20"},
    {REQUEST_URI = "/api/battery?", QUERY_STRING = ""},
    {REQUEST_URI = "/api/battery?token=" .. secret, QUERY_STRING = "token=" .. secret},
    {REQUEST_URI = "/api/%62attery"},
    {REQUEST_URI = "/api//battery"},
    {REQUEST_URI = "/api/battery/"},
    {REQUEST_METHOD = "POST"}, {REQUEST_METHOD = "HEAD"}, {REQUEST_METHOD = "PUT"},
    {CONTENT_LENGTH = "1"}, {headers = {["transfer-encoding"] = "chunked"}},
    {HTTP_AUTHORIZATION = false, HTTP_COOKIE = "ap_sid=" .. secret},
    {HTTP_AUTHORIZATION = "Bearer " .. secret},
    {HTTP_AUTHORIZATION = "C3Battery  " .. secret},
    {HTTP_AUTHORIZATION = auth .. " "},
    {HTTP_AUTHORIZATION = auth:sub(1, -2) .. "b"},
    {HTTP_AUTHORIZATION = "C3Battery " .. ("8a"):rep(32)},
    {HTTP_AUTHORIZATION = "C3Battery " .. ("7A"):rep(32)},
}) do
    expect(change, 404, 0)
end

for _, malformed in ipairs({
    config_good .. "\n", ("x"):rep(161), config_good:gsub(peer, listener, 1),
    config_good:gsub("192", "269"), (config_good:gsub(secret, secret:sub(1, -2))),
}) do
    config = malformed
    expect(nil, 404, 0)
end

config = config_good
for _, payload in ipairs({empty, fresh, stale, '{"percent":100,"external_power":null,"sample_age_s":0,"mcu_low":false}'}) do
    rpc = wrap(payload)
    expect(nil, 200, 1, payload)
end
rpc = wrap(fresh)
expect({REMOTE_ADDR = "::ffff:" .. peer, SERVER_ADDR = "::ffff:" .. listener}, 200, 1, fresh)
for _, malformed in ipairs({
    "", ("x"):rep(257), '{}', '{"payload":"' .. fresh .. '"}',
    wrap(fresh) .. '{"payload":"extra"}',
    wrap(fresh:gsub("15", "101")), wrap(fresh:gsub("15", "015")), wrap(fresh:gsub("15", "15e0")),
    wrap(fresh:gsub("12", "null")), wrap(fresh:gsub("12", "4294967296")),
    wrap(empty:gsub('"sample_age_s":null', '"sample_age_s":0')),
    wrap(fresh:gsub('"external_power":false', '"external_power":bogus')),
    wrap(fresh:gsub('"mcu_low":true', '"mcu_low":null')),
    wrap(fresh:gsub('"external_power":false', '"external_power":true')),
    wrap(fresh:gsub('}$', ',"metadata":true}')),
}) do
    rpc = malformed
    expect(nil, 503, 1)
end
rpc = nil
expect(nil, 503, 1)

-- Same credentials nowhere else, both with admin auth disabled and enabled.
for _, setting in ipairs({"0", "1"}) do
    auth_enabled = setting
    expect({REQUEST_URI = "/api?action=save_security", PATH_INFO = "", QUERY_STRING = "action=save_security"}, 403, 0)
    expect({REQUEST_URI = "/api/battery/child", PATH_INFO = "/battery/child"}, 403, 0)
end
print("PASS: battery route TLS/authority/path/method, default-off, payload and admin boundaries")
