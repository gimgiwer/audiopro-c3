-- Setup AP only. Playback and device administration belong to MA/HA or SSH.
local uci = require("uci")
local ap_ip = "10.10.10.254"
local max_body = 512
local setup_state = "/var/run/c3-setup/"

local function respond(code, body)
    uhttpd.send("Status: " .. code .. "\r\nContent-Type: application/json\r\n"
        .. "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
        .. "X-Frame-Options: DENY\r\nReferrer-Policy: no-referrer\r\n"
        .. "Content-Security-Policy: default-src 'none'; frame-ancestors 'none'\r\n\r\n")
    uhttpd.send(body)
end

local function deny(code, reason)
    -- Only constant messages may be supplied. The submitted network or key is never echoed.
    respond(code, '{"ok":false,"error":"' .. reason .. '"}')
end

local function ipv4(addr)
    if type(addr) ~= "string" then return "" end
    return addr:match("^::ffff:(.+)$") or addr
end

local function setup_socket(env)
    if ipv4(env.SERVER_ADDR) ~= ap_ip then return false end
    local h = tonumber(ipv4(env.REMOTE_ADDR):match("^10%.10%.10%.(%d+)$"))
    return h ~= nil and h >= 1 and h <= 253
end

local function setup_active()
    local lease = io.open(setup_state .. "deadline", "r")
    if not lease then return false end
    local deadline = tonumber(lease:read("*l") or "")
    lease:close()
    local uptime = io.open("/proc/uptime", "r")
    if not uptime then return false end
    local now = tonumber((uptime:read("*l") or ""):match("^%d+"))
    uptime:close()
    return deadline ~= nil and now ~= nil and deadline > now and deadline <= now + 600
end

local function setup_host(host)
    return host == ap_ip or host == ap_ip .. ":80"
        or host == "setup.audiopro" or host == "setup.audiopro:80"
end

local function decode(s)
    if s:gsub("%%%x%x", ""):find("%", 1, true) then return nil end
    return (s:gsub("+", " "):gsub("%%(%x%x)", function(h)
        return string.char(tonumber(h, 16))
    end))
end

local function parse_body(raw)
    local result = {}
    local allowed = { ssid = true, security = true, key = true }
    for pair in raw:gmatch("[^&]+") do
        local k, v = pair:match("^([^=]+)=(.*)$")
        if not k or not allowed[k] or result[k] ~= nil then return nil end
        v = decode(v)
        if v == nil or v:find("[%z\001-\031\127]") then return nil end
        result[k] = v
    end
    if not result.ssid or not result.security or result.key == nil then return nil end
    return result
end

local function read_body(env)
    if env.CONTENT_TYPE ~= "application/x-www-form-urlencoded" then return nil end
    local size = tonumber(env.CONTENT_LENGTH or "")
    if not size or size < 1 or size > max_body or size % 1 ~= 0 then return nil end
    local chunks, total = {}, 0
    while total < size do
        local count, chunk = uhttpd.recv(size - total)
        if type(chunk) ~= "string" or count ~= #chunk or count == 0 then return nil end
        total = total + count
        if total > size then return nil end
        chunks[#chunks + 1] = chunk
    end
    return parse_body(table.concat(chunks))
end

local function set_network(cur, form)
    local ssid, security, key = form.ssid, form.security, form.key
    if #ssid < 1 or #ssid > 32 then return false, "Invalid SSID" end
    if security ~= "psk2" and security ~= "none" then
        return false, "Select WPA2-Personal or Open; this portal does not configure WPA3-only"
    end
    if security == "none" and key ~= "" then return false, "Open Wi-Fi cannot have a password" end
    if security == "psk2" and not (#key == 64 and key:match("^%x+$")) and
        (#key < 8 or #key > 63 or key:find("[^ -~]")) then
        return false, "WPA2 requires 8–63 printable ASCII characters or a 64-digit hex key"
    end

    local old_ssid = cur:get("wireless", "sta_iface", "ssid")
    local old_security = cur:get("wireless", "sta_iface", "encryption")
    if old_ssid == ssid and old_security ~= nil and old_security ~= security then
        -- A same-name network may be WPA3, mixed mode, or a more secure existing profile.
        -- Do not overwrite that mode. Ethernet/SSH stays the explicit recovery path.
        return false, "This network has a different saved security mode; use Ethernet recovery to change it"
    end

    local updates = {
        { "sta_iface", "ssid", ssid },
        { "sta_iface", "encryption", security },
        { "sta_iface", "disabled", "0" },
        { "radio0", "channel", "auto" },
        { "ap_iface", "disabled", "1" },
    }
    if security == "psk2" then
        updates[#updates + 1] = { "sta_iface", "key", key }
    elseif cur:get("wireless", "sta_iface", "key") ~= nil and
        not cur:delete("wireless", "sta_iface", "key") then
        return nil
    end
    -- A prior SSID may have left these cached. Retune when joining a new network.
    for _, opt in ipairs({ { "sta_iface", "bssid" }, { "radio0", "scan_list" } }) do
        if cur:get("wireless", opt[1], opt[2]) ~= nil and not cur:delete("wireless", opt[1], opt[2]) then
            return nil
        end
    end
    for _, opt in ipairs(updates) do
        if not cur:set("wireless", opt[1], opt[2], opt[3]) then return nil end
    end

    -- Mark an explicit station attempt before network reload. Failed commit never reloads.
    local attempt = io.open(setup_state .. "attempt", "w")
    if not attempt then return nil end
    attempt:close()
    if not cur:commit("wireless") then return nil end
    return true
end

local function network_list()
    -- This is a fixed command. External SSID text is parsed as text, never a command argument.
    local f = io.popen("(iwinfo radio0 scan 2>/dev/null || iwinfo phy0-sta0 scan 2>/dev/null)", "r")
    local seen, names = {}, {}
    if f then
        for line in f:lines() do
            local ssid = line:match('^%s*ESSID:%s*"(.*)"%s*$')
            if ssid and #ssid > 0 and #ssid <= 32 and not ssid:find("[%z\001-\031\127]")
                and not seen[ssid] and #names < 64 then
                seen[ssid] = true
                names[#names + 1] = '"' .. ssid:gsub('[\\"]', '\\%0') .. '"'
            end
        end
        f:close()
    end
    return '{"ok":true,"networks":[' .. table.concat(names, ",") .. ']}'
end

function handle_request(env)
    if not setup_socket(env) or not setup_host(env.HTTP_HOST) then
        return deny("403 Forbidden", "Use the C3 setup network")
    end
    -- uhttpd invokes this handler for the entire prefix; do not accept suffix aliases.
    if env.PATH_INFO and env.PATH_INFO ~= "" then
        return deny("404 Not Found", "Unknown setup route")
    end
    local cur = uci.cursor()
    if not cur or cur:get("wireless", "ap_iface", "disabled") ~= "0" or not setup_active() then
        return deny("403 Forbidden", "The setup network is disabled")
    end
    if env.REQUEST_METHOD == "GET" and env.QUERY_STRING == "scan" then
        return respond("200 OK", network_list())
    end
    if env.REQUEST_METHOD ~= "POST" or env.QUERY_STRING ~= "connect" then
        return deny("404 Not Found", "Unknown setup route")
    end
    -- uhttpd supplies arbitrary headers in this lowercase-keyed table, not CGI variables.
    local headers = env.headers
    if env.HTTP_ORIGIN ~= "http://" .. env.HTTP_HOST
        or type(headers) ~= "table" or headers["x-c3-setup"] ~= "1" then
        return deny("403 Forbidden", "Use the setup page to change Wi-Fi")
    end

    local form = read_body(env)
    if not form then return deny("400 Bad Request", "Invalid setup form") end
    local ok, err = set_network(cur, form)
    if ok == false then return deny("422 Unprocessable Entity", err) end
    if not ok then return deny("500 Internal Server Error", "Wi-Fi settings could not be saved") end
    -- Give the on-AP browser time to receive the response; fallback monitors real DHCP.
    respond("200 OK", '{"ok":true}')
    os.execute("(sleep 2 && /sbin/wifi reload) >/dev/null 2>&1 &")
end
