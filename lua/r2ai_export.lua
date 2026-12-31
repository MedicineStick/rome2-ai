-- Run manually through Consul Scriptum in a loaded single-player campaign.
local root = __BRIDGE_PATH__
local game = consul._game()
local model = game:model()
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
consul.console.write("R2AI exported turn " .. turn .. ". Run Python planner.")
