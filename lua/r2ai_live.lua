-- Run manually through Consul Scriptum in a loaded single-player campaign.
local root = __BRIDGE_PATH__
local function export_from_model(model)
local factions = model:world():faction_list()
local turn = model:turn_number()
local active = {}
local rows = {}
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
            rows[#rows+1] = row("F", key, f:is_human() and 1 or 0,
                regions, f:military_force_list():num_items(), f:treasury(),
                f:total_food(), f:num_factions_in_war_with(), f:num_allies())
        end
    end
end
for key,f in pairs(active) do
    if not f:is_human() then
        for target,value in pairs(f:faction_attitudes()) do
            if active[target] and target ~= key and type(value) == "number" then
                rows[#rows+1] = row("A", key, target, math.floor(value))
            end
        end
    end
end
-- In-memory token means previously generated orders cannot apply after a new export.
r2ai_export_counter = (r2ai_export_counter or 0) + 1
local token = tostring(os.time()) .. "-" .. tostring(r2ai_export_counter)
local path = root .. "/state.tsv"
local file = assert(io.open(path .. ".tmp", "w"))
file:write(row("R2AI1",turn,token), "\n", table.concat(rows,"\n"), "\n")
file:close()
assert(os.rename(path .. ".tmp", path))
r2ai_pending = {turn=turn, token=token, consumed=false}
consul.console.write("R2AI exported turn " .. turn .. ". Waiting for external planner.")

end

-- Asynchronous, bounded timer. Only accept orders generated for the exact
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
r2ai_live_human = true
local function wait_for_orders()
    local ticket = r2ai_pending
    if not ticket or ticket.consumed or not r2ai_live_enabled then return end
    r2ai_live_timer_id = "r2ai_poll_" .. ticket.token
    r2ai_live_deadline = os.time() + 300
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
    if not ok then consul.console.write("R2AI live start failed: " .. tostring(err)) end
end
r2ai_live_end = function(context)
    if context:faction():is_human() then
        r2ai_live_human = false
        r2ai_pending = nil
    end
end
r2ai_live_timer = function(context)
    if not r2ai_live_enabled or not r2ai_live_human or context.string ~= r2ai_live_timer_id then return end
    local ok, err = pcall(function()
        local ticket = r2ai_pending
        if not ticket or ticket.consumed then return end
        if os.time() > r2ai_live_deadline then
            consul.console.write("R2AI decision timed out; vanilla AI continues.")
            return
        end
        local file = io.open(root .. "/orders.tsv", "r")
        local header
        if file then header = file:read("*l"); file:close() end
        local expected = "R2AI1\t" .. ticket.turn .. "\t" .. ticket.token
        if header == expected then
            dofile(root .. "/r2ai_apply_verified.lua")
        else
            consul._game():add_time_trigger(r2ai_live_timer_id, 2)
        end
    end)
    if not ok then
        r2ai_pending = nil
        consul.console.write("R2AI live timer stopped: " .. tostring(err))
    end
end
table.insert(events.FactionTurnStart, r2ai_live_start)
table.insert(events.FactionTurnEnd, r2ai_live_end)
table.insert(events.TimeTrigger, r2ai_live_timer)
-- User invokes manually during their campaign turn.
local ok, err = pcall(begin)
if not ok then consul.console.write("R2AI initial export failed: " .. tostring(err)) end
consul.console.write("R2AI live mode enabled. Stop with: r2ai_live_enabled=false")
