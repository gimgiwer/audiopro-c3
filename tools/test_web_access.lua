-- Run from the repository root with Lua 5.1. All device effects are mocked.
local config, writes, exec_count, receives, response, pending, fixture_session
local api = arg[1] or "files/www/api.lua"

package.preload.uci = function()
    return {
        cursor = function()
            return {
                get = function(_, file, section, option)
                    return config[table.concat({file, section, option}, ".")]
                end,
                set = function(_, file, section, option, value)
                    local name = table.concat({file, section, option}, ".")
                    config[name] = value
                    writes[#writes + 1] = name
                end,
                commit = function(_, file)
                    writes[#writes + 1] = "commit:" .. file
                end,
            }
        end,
    }
end

io.popen = function() return nil end
io.open = function(path, mode)
    if fixture_session and mode == "r" and path == "/tmp/ap_sessions/" .. fixture_session then
        return {
            read = function() return "username=fixture\nexpires=" .. (os.time() + 60) .. "\n" end,
            close = function() end,
        }
    end
    error("Unexpected filesystem access")
end
os.execute = function() exec_count = exec_count + 1 return 0 end
os.remove = function() error("Unexpected file removal") end
uhttpd = {
    send = function(s) response[#response + 1] = s end,
    recv = function()
        receives = receives + 1
        local body = pending
        pending = nil
        return body
    end,
}

local function reset(auth, ap)
    config = {
        ["mcud.main.auth_enabled"] = auth,
        ["wireless.ap_iface.disabled"] = ap,
    }
    writes, exec_count, receives, response, pending = {}, 0, 0, {}, nil
    fixture_session = nil
end

local function request(env, query, method, body)
    response, pending = {}, body
    env.QUERY_STRING = query or "action=check_auth"
    env.REQUEST_METHOD = method or "GET"
    handle_request(env)
    return table.concat(response)
end

local function has(response_text, needle)
    assert(response_text:find(needle, 1, true), "missing response: " .. needle)
end

local function denied(env, reason)
    local result = request(env)
    has(result, "Status: 403 Forbidden")
    has(result, reason or "Use the setup network or authenticated HTTPS")
    assert(exec_count == 0 and receives == 0 and #writes == 0, "denial performed device effects")
end

dofile(api)
local setup = {SERVER_ADDR = "10.10.10.254", REMOTE_ADDR = "10.10.10.101"}
local lan = {SERVER_ADDR = "192.168.10.20", REMOTE_ADDR = "192.168.10.30"}
local lan_https = {SERVER_ADDR = lan.SERVER_ADDR, REMOTE_ADDR = lan.REMOTE_ADDR, HTTPS = "on"}

reset("0", "0")
has(request(setup), '"auth_required":false')
has(request({SERVER_ADDR = "::ffff:10.10.10.254", REMOTE_ADDR = "::ffff:10.10.10.110"}),
    '"auth_required":false')

for _, env in ipairs({
    lan,
    lan_https,
    {},
    {SERVER_ADDR = setup.SERVER_ADDR},
    {REMOTE_ADDR = setup.REMOTE_ADDR},
    {SERVER_ADDR = "2001:db8::20", REMOTE_ADDR = "2001:db8::30", HTTPS = "on"},
    {SERVER_ADDR = setup.SERVER_ADDR, REMOTE_ADDR = lan.REMOTE_ADDR},
    {SERVER_ADDR = setup.SERVER_ADDR, REMOTE_ADDR = "10.10.10.0"},
    {SERVER_ADDR = setup.SERVER_ADDR, REMOTE_ADDR = "10.10.10.254"},
    {SERVER_ADDR = setup.SERVER_ADDR, REMOTE_ADDR = "10.10.10.255"},
    {
        SERVER_ADDR = lan.SERVER_ADDR,
        REMOTE_ADDR = lan.REMOTE_ADDR,
        HTTP_HOST = setup.SERVER_ADDR,
        HTTP_X_FORWARDED_FOR = setup.REMOTE_ADDR,
        headers = {["x-forwarded-for"] = setup.REMOTE_ADDR, host = setup.SERVER_ADDR},
    },
}) do
    denied(env)
end

for _, disabled in ipairs({"1", ""}) do
    reset("0", disabled)
    denied(setup)
end
reset("0", nil)
denied(setup)

reset("1", "0")
denied(lan)
has(request(lan_https), '"auth_required":true')
has(request(lan_https, "action=save_security"), "Status: 403 Forbidden")
has(request(lan_https, "action=flash_firmware"), "Status: 403 Forbidden")
has(request(lan_https, "action=upload", "POST"), "Status: 403 Forbidden")
assert(exec_count == 0 and receives == 0 and #writes == 0, "anonymous HTTPS performed effects")
fixture_session = string.rep("a", 64)
lan_https.HTTP_COOKIE = "ap_sid=" .. fixture_session
has(request(lan_https), '"logged_in":true')
lan_https.HTTP_COOKIE = nil

reset("0", "0")
local result = request(setup, nil, "POST", "action=wifi_connect&ssid=fixture-network")
has(result, '"status":"ok"')
assert(config["wireless.sta_iface.ssid"] == "fixture-network", "setup did not save station")
assert(config["wireless.sta_iface.disabled"] == "0", "setup did not enable station")
assert(config["wireless.ap_iface.disabled"] == "1", "setup did not hand off AP")
assert(writes[#writes] == "commit:wireless" and exec_count == 1, "setup work did not finish")
print("PASS: setup recovery works; offline authorization checks rejected other connections")
