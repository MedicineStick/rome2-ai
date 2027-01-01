-- Run manually during the human turn, or automatically from the campaign startup hook.
local root = __BRIDGE_PATH__
local order_wait_seconds = __ORDER_WAIT_SECONDS__
local autoload = r2ai_autoload_boot == true
local function lifecycle(message)
    local file = io.open(root .. "/lifecycle.log", "a")
    if file then
        file:write(tostring(os.time()), " ", message, "\n")
        file:close()
    end
end
local function export_from_model(model)
local factions = model:world():faction_list()
local turn = model:turn_number()
local active, region_owner = {}, {}
local rows = {"C\tglobal_trade\t1"}
if type(r2ai_campaign_id) == "string" and r2ai_campaign_id:match("^%d+%-%x+%-%d+$") then
    rows[#rows+1] = "C\tcampaign_id\t" .. r2ai_campaign_id
end
local function key_ok(s) return type(s) == "string" and s:match("^[%w_]+$") end
local function row(...)
    local result = {}
    for i=1,select("#", ...) do result[i] = tostring(select(i, ...)) end
    return table.concat(result, "\t")
end
for i=0,factions:num_items()-1 do
    local f = factions:item_at(i)
    local key = f:name()
    if key ~= "rebels" and key_ok(key) then
        local regions = f:region_list():num_items()
        if regions > 0 then
            active[key] = f
            local list = f:region_list()
            for j=0,list:num_items()-1 do region_owner[list:item_at(j):name()] = key end
            rows[#rows+1] = row("F", key, f:is_human() and 1 or 0,
                regions, f:military_force_list():num_items(), f:treasury(),
                f:total_food(), f:num_factions_in_war_with(), f:num_allies())
        end
    end
end
-- Territory keys and adjacency are observations of the actual loaded map.
-- No coastal/port claim is inferred from region names.
for key,f in pairs(active) do
    local regions = f:region_list()
    for j=0,regions:num_items()-1 do
        local region = regions:item_at(j)
        local name = region:name()
        if key_ok(name) then
            local ok, adjacent = pcall(function()
                local names = {}
                local list = region:adjacent_region_list()
                for k=0,list:num_items()-1 do
                    local neighbor = list:item_at(k):name()
                    if key_ok(neighbor) then names[#names+1] = neighbor end
                end
                table.sort(names)
                return table.concat(names, ",")
            end)
            rows[#rows+1] = row("R", name, key, ok and adjacent or "?")
        end
    end
end
for key,f in pairs(active) do
    local route_ok, available = pcall(function() return f:unused_international_trade_route() end)
    if route_ok and type(available) == "boolean" then
        rows[#rows+1] = row("G", key, available and 1 or 0)
    end
    if not f:is_human() then
        local attitudes = f:faction_attitudes()
        local treaty_ok, treaties = pcall(function() return f:treaty_details() end)
        local borders_ok, borders = pcall(function()
            local adjacent = {}
            local regions = f:region_list()
            for j=0,regions:num_items()-1 do
                local list = regions:item_at(j):adjacent_region_list()
                -- Resolve ownership through pre-indexed region names, never call a
                -- method on a potentially empty owner object.
                for k=0,list:num_items()-1 do
                    local owner = region_owner[list:item_at(k):name()]
                    if owner and owner ~= key then adjacent[owner] = true end
                end
            end
            return adjacent
        end)
        local known = {}
        for target,value in pairs(attitudes) do
            if active[target] and target ~= key and type(value) == "number" then
                rows[#rows+1] = row("A", key, target, math.floor(value))
                known[target] = true
            end
        end
        -- Treaty knowledge is independent of reported attitude. Global trade
        -- may use a known bilateral treaty even when no attitude is reported.
        if treaty_ok and type(treaties) == "table" then
            for target,details in pairs(treaties) do
                if active[target] and target ~= key and type(details) == "table" then
                    local names = {}
                    for index,name in pairs(details) do
                        if type(index) == "number" and key_ok(name) and name:match("^current_treaty_") then
                            names[#names+1] = name
                        end
                    end
                    table.sort(names)
                    rows[#rows+1] = row("T", key, target, table.concat(names, ","))
                    known[target] = true
                end
            end
        end
        if borders_ok then
            for target in pairs(known) do rows[#rows+1] = row("N", key, target, borders[target] and 1 or 0) end
        end
    end
end
-- In-memory token means previously generated orders cannot apply after a new export.
r2ai_export_counter = (r2ai_export_counter or 0) + 1
local stamp = tostring(os.time())
-- A Lua VM reset can occur in the same second as the last export.
-- Never reuse the previous on-disk token, even across VM resets.
local old = io.open(root .. "/state.tsv", "r")
if old then
    local line = old:read("*l") or ""
    old:close()
    local old_stamp, old_counter = line:match("\t(%d+)%-(%d+)$")
    if old_stamp == stamp then
        r2ai_export_counter = math.max(r2ai_export_counter, tonumber(old_counter) + 1)
    end
end
local token = stamp .. "-" .. tostring(r2ai_export_counter)
local path = root .. "/state.tsv"
local file = assert(io.open(path .. ".tmp", "w"))
file:write(row("R2AI2",turn,token), "\n", table.concat(rows,"\n"), "\n")
file:close()
assert(os.rename(path .. ".tmp", path))
r2ai_pending = {version="R2AI2", turn=turn, token=token, consumed=false, global_trade=true}
r2ai_offers = {}
lifecycle("Exported turn " .. turn .. " token " .. token)
consul.console.write("R2AI exported turn " .. turn .. ". Waiting for external planner.")

end

-- Asynchronous timer bounded by the human turn (optional wall-clock deadline).
-- Only accept orders generated for the exact
-- current export, during the human's turn. Never end turns automatically.
assert(type(events) == "table" and type(events.FactionTurnStart) == "table"
    and type(events.FactionTurnEnd) == "table" and type(events.TimeTrigger) == "table",
    "Required event tables unavailable")
local function remove_callback(list, old)
    if not old then return end
    for i=#list,1,-1 do if list[i] == old then table.remove(list,i) end end
end
remove_callback(events.FactionTurnStart, r2ai_auto_callback)
remove_callback(events.FactionTurnStart, r2ai_live_start)
remove_callback(events.FactionTurnEnd, r2ai_live_end)
remove_callback(events.TimeTrigger, r2ai_live_timer)
r2ai_auto_enabled = false
r2ai_live_enabled = true
r2ai_live_human = not autoload
r2ai_pending = nil
r2ai_offers = {}
r2ai_list_offers = function() consul.console.write("R2AI: no current offers; wait for planner.") end
r2ai_accept_offer = function() error("No current offer; wait for planner") end
r2ai_decline_offer = r2ai_accept_offer
local function wait_for_orders()
    local ticket = r2ai_pending
    if not ticket or ticket.consumed or not r2ai_live_enabled then return end
    r2ai_live_timer_id = "r2ai_poll_" .. ticket.token
    r2ai_live_deadline = order_wait_seconds > 0 and (os.time() + order_wait_seconds) or nil
    consul._game():add_time_trigger(r2ai_live_timer_id, 2)
end
local function begin()
    assert(consul._game(), "Campaign game interface unavailable")
    export_from_model(consul._game():model())
    wait_for_orders()
end
r2ai_live_start = function(context)
    if not r2ai_live_enabled then return end
    local ok, err = pcall(function()
        if not context:faction():is_human() then return end
        r2ai_live_human = true
        begin()
    end)
    if not ok then
        lifecycle("Live start failed: " .. tostring(err))
        consul.console.write("R2AI live start failed: " .. tostring(err))
    end
end
r2ai_live_end = function(context)
    if context:faction():is_human() then
        r2ai_live_human = false
        if r2ai_pending and not r2ai_pending.consumed then
            lifecycle("Human turn ended before order processing: " .. r2ai_pending.turn .. " token " .. r2ai_pending.token)
        end
        r2ai_pending = nil
        r2ai_offers = {}
    end
end
r2ai_live_timer = function(context)
    if not r2ai_live_enabled or not r2ai_live_human or context.string ~= r2ai_live_timer_id then return end
    local ok, err = pcall(function()
        local ticket = r2ai_pending
        if not ticket or ticket.consumed then return end
        if r2ai_live_deadline and os.time() > r2ai_live_deadline then
            lifecycle("Order processing timed out: " .. ticket.turn .. " token " .. ticket.token)
            consul.console.write("R2AI decision timed out; vanilla AI continues.")
            return
        end
        local file = io.open(root .. "/orders.tsv", "r")
        local header
        if file then header = file:read("*l"); file:close() end
        local expected = ticket.version .. "\t" .. ticket.turn .. "\t" .. ticket.token
        if header == expected then
            dofile(root .. "/r2ai_apply_verified.lua")
        else
            consul._game():add_time_trigger(r2ai_live_timer_id, 2)
        end
    end)
    if not ok then
        r2ai_pending = nil
        lifecycle("Live timer stopped: " .. tostring(err))
        consul.console.write("R2AI live timer stopped: " .. tostring(err))
    end
end
table.insert(events.FactionTurnStart, r2ai_live_start)
table.insert(events.FactionTurnEnd, r2ai_live_end)
table.insert(events.TimeTrigger, r2ai_live_timer)
if autoload then
    -- Loading or returning from battle does not establish whose turn it is.
    -- Defer export and order application to the next actual human turn.
    lifecycle("Automatic live registration; waiting for human turn.")
else
    -- User invokes manually during their campaign turn.
    lifecycle("Manual live registration.")
    local ok, err = pcall(begin)
    if not ok then
        lifecycle("Initial export failed: " .. tostring(err))
        consul.console.write("R2AI initial export failed: " .. tostring(err))
    end
    consul.console.write("R2AI live mode enabled. Stop with: r2ai_live_enabled=false")
end
